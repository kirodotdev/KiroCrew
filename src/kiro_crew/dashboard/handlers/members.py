"""Crew Members HTTP handlers — roster and per-member DM thread binding.

The Crew Members page talks to each crew member in one durable, pinned DM
thread. The thread's slot key is DERIVED (``member-<slug>``) and its binding
lives in the member's own space (``members/<slug>/dm.json``), so the mapping
survives restarts independently of the slot layer's own persistence.

Member slots are born ONLY here, with ``mode="member"``: the generic slot
create endpoint's ``_CREATABLE_MODES`` deliberately excludes it, and the
frontend's chat-ownership predicate (``isChatPageSurface``) does not admit it,
which is what keeps member threads out of the ordinary Sessions list with no
filtering code anywhere.

Dashboard-only surface: app tokens are denied outright (deny-by-default, same
posture as slot access — an app has no business enumerating the user's crews
or opening threads that speak as them). The one exception is ``members_app``:
an app holding ``permissions.bots`` sees the Bots the owner ticked for it, as a
roster of its own shape, their goals, and a fixed-text wake; never a thread.
"""

from __future__ import annotations

import importlib as _importlib
import sys as _sys
from typing import TYPE_CHECKING

from kiro_crew import _facade_mirror

# This module is the facade of the Crew Members routes: every name is reached through it
# as ``kiro_crew.dashboard.handlers.members.<name>``. A read is served by the owner that
# binds the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` -- reaches every
# owner holding it (:mod:`kiro_crew._facade_mirror`). Owners never import this module. New
# work goes to the owner of its responsibility:
#   ``members_access`` -- the app-caller denial, the app Bot-scope gate, the owner-read
#     audit and the slug's names
#   ``members_app`` -- what an app token with ``permissions.bots`` sees: the trimmed
#     roster, the goals, and the wake
#   ``members_roster`` -- the roster list and the member-log attribution it is served under
#   ``members_thread`` -- opening, binding and pinning a crewmate's DM thread
#   ``members_thread_turns`` -- the first welcome and fresh start on that thread
#   ``members_drawer`` -- one member's projections, activity and notes
#   ``members_rules`` -- reading and writing a crewmate's permanent rules
#   ``members_soul`` -- reading and writing a Bot's own Soul
#   ``members_writing_style`` -- reading, writing and deleting a Bot's writing style
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.dashboard.handlers.members_access",
    "kiro_crew.dashboard.handlers.members_app",
    "kiro_crew.dashboard.handlers.members_roster",
    "kiro_crew.dashboard.handlers.members_thread",
    "kiro_crew.dashboard.handlers.members_thread_turns",
    "kiro_crew.dashboard.handlers.members_drawer",
    "kiro_crew.dashboard.handlers.members_rules",
    "kiro_crew.dashboard.handlers.members_soul",
    "kiro_crew.dashboard.handlers.members_writing_style",
)  # the loop below imports them in this order
#: Owners loaded on the first read or write of one of their names, each with every name
#: it binds. The writing style routes run only when the owner opens or saves a Bot's
#: writing style, so a gateway start loads neither them nor their record module
#: (``no-new-work-on-gateway-boot-path``). The install checks a loaded owner against its
#: list, and ``test_members_handler_facade.py`` loads it first to hold the list true.
_LAZY_OWNERS = {
    "kiro_crew.dashboard.handlers.members_writing_style": (
        "Any KiroCrewConfig Literal MemberSlugError _BotChanged _CommitCheck"
        " _RecordUnreadable _StaleRevision _agents_are_readable _answer _audit"
        " _change_refused _crew_is_shared_for _delete_for_member _deny_app_caller _gate"
        " _logger _member_after_write _names_on_slug _refresh_desk_line _refusal"
        " _resolve_member _sel _slug _stale_refused _unreadable_refused"
        " _write_for_existing_member"
        " api_member_writing_style_delete api_member_writing_style_get"
        " api_member_writing_style_put asyncio logging members_mod"
        " require_owner_dashboard_request style_mod web"
    ).split(),
}
for _owner in _OWNERS:
    if _owner not in _LAZY_OWNERS:
        _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(
    _facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=(), lazy=_LAZY_OWNERS).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.dashboard.handlers.members_access import (  # noqa: F401
        _app_bot_gate,
        _audit_owner_read,
        _audit_teammate_denied,
        _audit_teammate_read,
        _deny_app_caller,
        _member_name_is_addressable,
        _member_names_for_slug,
        _not_found,
        _sel,
        _slug_is_claimed_by_any_member,
        _teammate_admitted,
        _teammate_reaches_bot,
    )
    from kiro_crew.dashboard.handlers.members_app import (  # noqa: F401
        STATUS_BUSY,
        STATUS_IDLE,
        WAKE_REF_CHARS,
        WAKE_REF_MAX_CHARS,
        _bad,
        _bot_row,
        _goals,
        _resolve,
        _roster,
        _thread_key,
        api_member_wake,
        app_bot_goals,
        app_bot_list,
        bot_goals_body,
        is_wake_ref,
    )
    from kiro_crew.dashboard.handlers.members_drawer import (  # noqa: F401
        _ACTIVITY_LIMIT,
        _ACTIVITY_PAGE,
        _parse_activity_ts,
        api_member_activity,
        api_member_briefing,
        api_member_projections,
    )
    from kiro_crew.dashboard.handlers.members_roster import (  # noqa: F401
        _SEQ_NO_LOG,
        _SEQ_UNATTRIBUTABLE,
        _SOURCE_BUILTIN,
        _SOURCE_KIROCREW,
        _SOURCE_PACKAGE,
        RESERVED_DEFAULT_MEMBER,
        _absence_is_confirmed,
        _as_epoch,
        _build_roster,
        _last_build,
        _live_fields,
        _live_slot_has_person_rows,
        _live_slot_has_rows,
        _logged_slugs,
        _member_is_created,
        _recency_for_row,
        _roster_only,
        _slot_flush_generation,
        _slot_has_unflushed_rows,
        _stamp_welcome_claimed,
        _transcript_holds_message,
        _transcript_holds_person_message,
        api_members,
        normalize_member_source,
        read_dm_thread_message_state,
        unchatted_legacy_bindings,
    )
    from kiro_crew.dashboard.handlers.members_rules import (  # noqa: F401
        api_member_rules_get,
        api_member_rules_put,
        logger,
    )
    from kiro_crew.dashboard.handlers.members_soul import (  # noqa: F401
        _soul_audit,
        _soul_logger,
        _soul_refusal,
        api_member_soul_get,
        api_member_soul_put,
    )
    from kiro_crew.dashboard.handlers.members_thread import (  # noqa: F401
        _FIRST_OPEN_LOCKS,
        _bind_member_workspace,
        _bind_thread,
        _first_open_lock,
        _guard_and_pin_private_store,
        _member_thread_slot,
        _member_workspace_project,
        _open_thread,
        _seed_member_approval,
        _thread_busy,
        _thread_open,
        api_member_thread,
        open_member_thread,
        retire_stale_member_slot,
    )
    from kiro_crew.dashboard.handlers.members_thread_turns import (  # noqa: F401
        _FRESH_START_POLL_SECS,
        _FRESH_START_STOP_WAIT_SECS,
        _drop_queue_entries,
        _queue_pending,
        _turn_busy,
        _turn_ends_within,
        _work_pending,
        _written_held_ids,
        api_member_fresh_start,
        api_member_greet,
    )
    from kiro_crew.dashboard.handlers.members_writing_style import (  # noqa: F401
        _agents_are_readable,
        _answer,
        _audit,
        _BotChanged,
        _change_refused,
        _CommitCheck,
        _crew_is_shared_for,
        _delete_for_member,
        _gate,
        _logger,
        _member_after_write,
        _names_on_slug,
        _RecordUnreadable,
        _refresh_desk_line,
        _refusal,
        _resolve_member,
        _slug,
        _stale_refused,
        _StaleRevision,
        _unreadable_refused,
        _write_for_existing_member,
        api_member_writing_style_delete,
        api_member_writing_style_get,
        api_member_writing_style_put,
    )
if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    import kiro_crew.dashboard.handlers as _h  # noqa: F401
    from kiro_crew import member_goals  # noqa: F401
    from kiro_crew import member_writing_style as style_mod  # noqa: F401
    from kiro_crew import members as members_mod  # noqa: F401
    from kiro_crew.apps.bot_grants import (  # noqa: F401
        BOT_SCOPE_READ,
        BOT_SCOPE_WAKE,
    )
    from kiro_crew.config.loader import (  # noqa: F401
        KiroCrewConfig,
        default_project_dir,
        load_config_with_content_stamp,
    )
    from kiro_crew.config.sections import (  # noqa: F401
        MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE,
    )
    from kiro_crew.dashboard import (  # noqa: F401
        members_roster_agent,
        members_roster_goals,
        members_roster_last,
    )
    from kiro_crew.dashboard.chat_persistence import (  # noqa: F401
        pin_private_agent_store,
        rehydrate_slot_from_history_async,
    )
    from kiro_crew.dashboard.chat_utils import (  # noqa: F401
        effective_session_key,
    )
    from kiro_crew.dashboard.conditional_get import (  # noqa: F401
        conditional_json_response,
    )
    from kiro_crew.dashboard.crew_api_owner_remote import (  # noqa: F401
        admitted,
    )
    from kiro_crew.dashboard.handlers._shared import (  # noqa: F401
        require_owner_dashboard_request,
    )
    from kiro_crew.dashboard.handlers.crew_board_flight import (  # noqa: F401
        BoardAnswer,
        shared_board,
    )
    from kiro_crew.dashboard.slot_approval_seed import (  # noqa: F401
        seed_slot_approval,
    )
    from kiro_crew.dashboard.state import (  # noqa: F401
        DashboardState,
        request_slot_origin,
    )
    from kiro_crew.external_text import (  # noqa: F401
        redact_external_text,
    )
    from kiro_crew.members import (  # noqa: F401
        MemberSlugError,
    )
    from kiro_crew.shared_crew.participants import dropped as participants_dropped  # noqa: F401
    from kiro_crew.shared_crew.participants import ordered as ordered_participants  # noqa: F401
