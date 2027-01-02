"""Route registration for the Crew API (``/v1/``).

Each route but ``/v1/crew/grant`` is served through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route`.
The Bot roster wraps the handler of an existing ``/api/*`` route, whose twin stays
registered for the clients that still call it. So do the artifact library, an artifact's
version list and its comments, for the machine owner alone (``crew_api_owner_artifacts``),
a Bot's goals and their writes (``crew_api_owner_goals``), the list of change cards
(``crew_api_owner_cards``), one Bot's configuration (``crew_api_owner_bot_config``) and its
own MCP servers (``crew_api_owner_bot_mcp``).
One Bot's health has no twin (``crew_api_owner_bot_health``).
The grant-request and grant routes have
no twin: they are the owner's side of local authorization (``crew_api_grant_requests``). Nor
have the approval routes: they name a tool approval by an ``apr_`` id the dashboard's
own routes do not have (``crew_api_approvals``). Nor have the question routes: they name
a question card or an MCP server's form or link by a ``que_`` id (``crew_api_questions``).
Nor have the decision card routes: they answer through the chat send
(``crew_api_decision_cards``).
Nor has a change card's decision: it runs
the card's plan through the routes the plan names (``crew_api_owner_cards``).
Nor have the gateway-wide settings: a closed list, checked and saved as the dashboard's
config write does (``crew_api_owner_settings``).

``test/fixtures/crew_api_owner_openapi.json`` describes every Owner route registered
here, and ``test_crew_api_owner.py`` fails when a route and its description
disagree.

Public tier: ``/v1/models``, ``/v1/responses``, ``/v1/responses/{response_id}``,
``/v1/responses/{response_id}/input_items``,
``/v1/responses/{response_id}/cancel``, ``/v1/conversations``,
``/v1/conversations/{conversation_id}``,
``/v1/conversations/{conversation_id}/items``, ``/v1/crew/events``,
``/v1/crew/approvals``, ``/v1/crew/approvals/{approval_id}``,
``/v1/crew/capabilities`` and
``/v1/crew/info``, each served by its own handler behind the same ``owner_route``
gate. ``/v1/models`` also serves a verified app
credential with an empty list until a grant carries a Bot range or a route lets
an app run an agent. The owner gets the full catalog; the four ``/v1/responses``
routes, the six ``/v1/conversations`` routes, the event stream and the two read-only
approval routes serve the owner, an app within its grant's scopes and, on some of them,
the owner's remote credential (``crew_api_owner_remote.ROUTES``).
``/v1/crew/capabilities`` and ``/v1/crew/info`` serve the machine owner and a verified
app credential, and ``info`` also the remote one; the app's ``agents`` come from its
grant alone.
``POST /v1/crew/approvals/{approval_id}/decision`` is not behind ``owner_route`` either:
it takes only the embed credential, which the embed page under ``/embed`` holds after
the owner signs in there (``crew_api_embed``, ``crew_api_embed_decision``).
``/v1/crew/grant`` is not behind ``owner_route``: it serves an app credential its own
grant and answers a first-party session 404 (``crew_api_grant_self``). It, ``POST
/v1/crew/bots`` and ``POST /v1/crew/github/commands/{command_id}`` judge their callers
themselves, and ``app_route`` judges an app's request to them again, as ``owner_route``
does. Nor is
``/v1/crew/token``, which takes no bearer: on the entry port it trades an entry grant's
secret for a token, and the owner makes that grant with ``POST /v1/crew/owner/grants``
(``crew_api_entry_grants``).
``/v1/crew/bots`` serves a verified app credential the Bots of its grant and the
machine owner every Bot (``crew_api_bots``). ``/v1/crew/bots/{bot_id}/goals`` and
``/v1/crew/bots/{bot_id}/reports`` read one of those Bots (``crew_api_bot_goals``), and
``/v1/crew/bots/{bot_id}/wake`` wakes one (``crew_api_bot_wake``).
``/v1/crew/artifacts`` creates and lists artifacts and ``/v1/crew/artifacts/{artifact_id}``
reads one, for the machine owner and for an app credential, which sees only what its
own grant created (``crew_api_artifacts``). ``PATCH`` and ``DELETE`` of one artifact and
its ``/versions`` keep that rule (``crew_api_artifact_changes``), and so do its
``/comments`` (``crew_api_artifact_comments``). ``/v1/crew/chats`` lists the user's
dashboard chats as metadata to the machine owner and to an app credential whose grant
holds the chat list scope (``crew_api_chats``), and creates one for the machine owner
alone (``crew_api_chat_create``).
``/v1/crew/chats/{chat_id}/items`` reads one listed chat's finished turns to the machine
owner alone (``crew_api_chat_items``). ``PATCH /v1/crew/chats/{chat_id}`` changes one
thing about a listed chat for the machine owner alone (``crew_api_chat_edit``).
``/v1/crew/chats/{chat_id}/messages`` sends one of them a message and ``.../cancel`` stops
its running turn, for the machine owner alone (``crew_api_chat_send``,
``crew_api_chat_cancel``); ``/continue`` continues one, for the machine owner alone
(``crew_api_chat_continue``); ``/close`` and ``/reopen`` close one and open it again
(``crew_api_chat_close``); the paths under ``/v1/crew/chats/{chat_id}/queue`` list, take
back and run the messages that wait there, for the machine owner alone
(``crew_api_chat_queue``). ``/v1/crew/knowledge/search`` searches the
user's knowledge library for the machine owner and for an app credential that holds
``knowledge.read`` and ``knowledge:read`` (``crew_api_knowledge``). ``/v1/crew/notifications``
puts a note in the user's bell for the machine owner and for an app credential that holds
``notifications.send`` and ``notifications:send`` (``crew_api_notifications``).
``/v1/crew/inbound-webhooks`` lists, creates, rotates and deletes the webhook connections
that send messages into the owner's chats, for the machine owner alone
(``crew_api_inbound_webhooks``).
``/v1/files`` keeps a file for its uploader's own turns, the machine owner's or an app
credential's that holds ``responses:write``, and ``/v1/files/{file_id}`` deletes it
(``crew_api_files``).
``/v1/crew/workflows/runs`` lists, starts, reads and cancels saved-workflow runs for the
machine owner and for an app credential that holds ``workflows.run`` and
``workflows:run``, each app only its own runs (``crew_api_workflows``).
``/v1/crew/memory/recall`` searches the user's Global memory for the machine owner and
for an app credential whose grant holds ``memory.read``, ``memory.global``,
``memory:read`` and the Global memory switch (``crew_api_memory``).
``/v1/crew/schedules`` lists and creates, ``/v1/crew/schedules/{schedule_id}`` changes and
deletes, and ``/v1/crew/schedules/{schedule_id}/run`` runs once the caller's own schedules,
for the machine owner and for an app credential that holds ``schedules.manage`` and
``schedules:manage`` (``crew_api_schedules``); each is a job of the cron store, run by
``crew_api_schedule_runs``.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import (
    crew_api_approvals,
    crew_api_bot_messaging_routes,
    crew_api_conversations,
    crew_api_decision_cards,
    crew_api_embed,
    crew_api_entry_grants,
    crew_api_files,
    crew_api_grant_changes,
    crew_api_grant_requests,
    crew_api_idempotency,
    crew_api_owner_artifacts,
    crew_api_owner_bot_mcp,
    crew_api_owner_bot_mcp_write,
    crew_api_questions,
    handlers,
)
from kiro_crew.dashboard.crew_api_artifact_changes import (
    api_artifact_delete,
    api_artifact_update,
    api_artifact_versions,
)
from kiro_crew.dashboard.crew_api_artifact_comments import (
    api_artifact_comments_create,
    api_artifact_comments_list,
)
from kiro_crew.dashboard.crew_api_artifacts import (
    api_artifact_create,
    api_artifact_list,
    api_artifact_read,
)
from kiro_crew.dashboard.crew_api_bot_create import ROUTE_KEY as BOT_CREATE_KEY
from kiro_crew.dashboard.crew_api_bot_create import api_bot_create
from kiro_crew.dashboard.crew_api_bot_goals import api_bot_goals, api_bot_reports
from kiro_crew.dashboard.crew_api_bot_wake import api_bot_wake, lose_running_wakes
from kiro_crew.dashboard.crew_api_bots import api_bots
from kiro_crew.dashboard.crew_api_chat_cancel import api_chat_turn_cancel
from kiro_crew.dashboard.crew_api_chat_close import api_chat_close, api_chat_reopen
from kiro_crew.dashboard.crew_api_chat_continue import api_chat_continue
from kiro_crew.dashboard.crew_api_chat_create import api_chat_create
from kiro_crew.dashboard.crew_api_chat_edit import api_chat_edit
from kiro_crew.dashboard.crew_api_chat_events import open_chat_event_streams
from kiro_crew.dashboard.crew_api_chat_items import api_chat_items
from kiro_crew.dashboard.crew_api_chat_names import CANCEL_PATH as CHAT_CANCEL_PATH
from kiro_crew.dashboard.crew_api_chat_names import CHAT_PATH
from kiro_crew.dashboard.crew_api_chat_names import CLOSE_PATH as CHAT_CLOSE_PATH
from kiro_crew.dashboard.crew_api_chat_names import CONTINUE_PATH as CHAT_CONTINUE_PATH
from kiro_crew.dashboard.crew_api_chat_names import ITEMS_PATH as CHAT_ITEMS_PATH
from kiro_crew.dashboard.crew_api_chat_names import MESSAGES_PATH as CHAT_MESSAGES_PATH
from kiro_crew.dashboard.crew_api_chat_names import PATH as CHATS_PATH
from kiro_crew.dashboard.crew_api_chat_names import QUEUE_PATH as CHAT_QUEUE_PATH
from kiro_crew.dashboard.crew_api_chat_names import QUEUED_PATH as CHAT_QUEUED_PATH
from kiro_crew.dashboard.crew_api_chat_names import REOPEN_PATH as CHAT_REOPEN_PATH
from kiro_crew.dashboard.crew_api_chat_names import RUN_QUEUED_PATH as CHAT_RUN_QUEUED_PATH
from kiro_crew.dashboard.crew_api_chat_queue import (
    api_chat_queue,
    api_chat_queue_delete,
    api_chat_queue_run,
)
from kiro_crew.dashboard.crew_api_chat_send import api_chat_message_send
from kiro_crew.dashboard.crew_api_chat_stream_route import PATH as CHAT_STREAM_PATH
from kiro_crew.dashboard.crew_api_chat_stream_route import api_chat_stream
from kiro_crew.dashboard.crew_api_chat_turn_events import open_chat_turn_streams
from kiro_crew.dashboard.crew_api_chats import api_chats
from kiro_crew.dashboard.crew_api_conversation_lists import (
    api_conversation_items,
    api_conversation_list,
)
from kiro_crew.dashboard.crew_api_embed_decision import api_embed_decision
from kiro_crew.dashboard.crew_api_events import api_events, close_event_waits
from kiro_crew.dashboard.crew_api_github_commands import ROUTE_KEY as GITHUB_COMMAND_KEY
from kiro_crew.dashboard.crew_api_github_commands import ROUTE_PATTERN as GITHUB_COMMAND_ROUTE
from kiro_crew.dashboard.crew_api_github_commands import api_github_command
from kiro_crew.dashboard.crew_api_grant_self import ROUTE_KEY as GRANT_SELF_KEY
from kiro_crew.dashboard.crew_api_grant_self import api_grant_self
from kiro_crew.dashboard.crew_api_inbound_webhooks import (
    api_inbound_webhook_create,
    api_inbound_webhook_delete,
    api_inbound_webhook_rotate,
    api_inbound_webhooks_list,
)
from kiro_crew.dashboard.crew_api_instance import api_capabilities, api_info
from kiro_crew.dashboard.crew_api_knowledge import api_knowledge_search
from kiro_crew.dashboard.crew_api_memory import api_memory_recall
from kiro_crew.dashboard.crew_api_models import api_models
from kiro_crew.dashboard.crew_api_notifications import api_notification_send
from kiro_crew.dashboard.crew_api_owner import app_route, owner_route
from kiro_crew.dashboard.crew_api_owner_bot_config import (
    avatar_route,
    delete_route,
    read_route,
    update_route,
)
from kiro_crew.dashboard.crew_api_owner_bot_health import health_route
from kiro_crew.dashboard.crew_api_owner_bot_register import register_route
from kiro_crew.dashboard.crew_api_owner_bot_restart import restart_route
from kiro_crew.dashboard.crew_api_owner_bot_wake import api_owner_bot_wake, lose_owner_wakes
from kiro_crew.dashboard.crew_api_owner_cards import (
    DECIDE_OPERATION,
    api_owner_card_decision,
    owner_cards_list_route,
    owner_cards_route,
)
from kiro_crew.dashboard.crew_api_owner_goals import owner_goals_route
from kiro_crew.dashboard.crew_api_owner_settings import (
    api_owner_settings_read,
    api_owner_settings_update,
)
from kiro_crew.dashboard.crew_api_public_approvals import api_approval_list, api_approval_read
from kiro_crew.dashboard.crew_api_response_background import lose_running_backgrounds
from kiro_crew.dashboard.crew_api_response_cancel import api_response_cancel
from kiro_crew.dashboard.crew_api_response_reads import api_response_input_items, api_response_read
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY, ResponseStore
from kiro_crew.dashboard.crew_api_responses import api_responses
from kiro_crew.dashboard.crew_api_schedule_runs import RUNS_ATTR, ScheduleRuns
from kiro_crew.dashboard.crew_api_schedules import (
    api_schedule_create,
    api_schedule_delete,
    api_schedule_list,
    api_schedule_run,
    api_schedule_update,
)
from kiro_crew.dashboard.crew_api_workflows import (
    api_workflow_run_cancel,
    api_workflow_run_read,
    api_workflow_runs_list,
    api_workflow_runs_start,
)


def register(app: web.Application) -> None:
    """Register the Crew API routes on *app*."""
    from kiro_crew.dashboard.handlers.agent_capabilities import api_member_capabilities

    # Literal paths: test_dashboard_route_table.py reads each slice's paths from source.
    # Twin of GET /api/members (routes/agents.py); the Bot prune gate holds both.
    app.router.add_get(
        "/v1/crew/owner/bots", owner_route(handlers.api_members, "crew_api.bots.list")
    )
    app.router.add_get(
        "/v1/crew/owner/grant-requests",
        owner_route(crew_api_grant_requests.list_grant_requests, "crew_api.grant_requests.list"),
    )
    app.router.add_get(
        "/v1/crew/owner/grant-requests/{request_id}",
        owner_route(crew_api_grant_requests.get_grant_request, "crew_api.grant_requests.get"),
    )
    app.router.add_get(
        "/v1/crew/owner/grants",
        owner_route(crew_api_grant_requests.list_grants, "crew_api.grants.list"),
    )
    # An entry grant, for an app on another machine (crew_api_entry_grants).
    app.router.add_post(
        "/v1/crew/owner/grants",
        owner_route(
            crew_api_entry_grants.create_entry_grant, crew_api_entry_grants.CREATE_OPERATION
        ),
    )
    app.router.add_delete(
        "/v1/crew/owner/grants/{grant_id}",
        owner_route(crew_api_grant_requests.revoke_grant, "crew_api.grants.revoke"),
    )
    app.router.add_patch(
        "/v1/crew/owner/grants/{grant_id}",
        owner_route(crew_api_grant_changes.update_grant, crew_api_grant_changes.UPDATE_OPERATION),
    )
    app.router.add_post(
        "/v1/crew/owner/grants/{grant_id}/resume",
        owner_route(crew_api_grant_changes.resume_grant, crew_api_grant_changes.RESUME_OPERATION),
    )
    # A new secret and expiry for the owner's own remote credential.
    app.router.add_post(
        "/v1/crew/owner/grants/{grant_id}/renew",
        owner_route(crew_api_entry_grants.renew_grant, crew_api_entry_grants.RENEW_OPERATION),
    )
    app.router.add_post(
        "/v1/crew/owner/grant-requests/{request_id}/decision",
        owner_route(crew_api_grant_requests.decide_grant_request, "crew_api.grant_requests.decide"),
    )
    app.router.add_get(
        "/v1/crew/owner/approvals",
        owner_route(crew_api_approvals.list_approvals, "crew_api.approvals.list"),
    )
    app.router.add_get(
        "/v1/crew/owner/approvals/{approval_id}",
        owner_route(crew_api_approvals.read_approval, "crew_api.approvals.read"),
    )
    app.router.add_post(
        "/v1/crew/owner/approvals/{approval_id}/decision",
        owner_route(crew_api_approvals.decide_approval, "crew_api.approvals.decide"),
    )
    app.router.add_get("/v1/crew/owner/questions", crew_api_questions.api_list_questions)
    app.router.add_get(
        "/v1/crew/owner/questions/{question_id}", crew_api_questions.api_read_question
    )
    app.router.add_post(
        "/v1/crew/owner/questions/{question_id}/answer", crew_api_questions.api_answer_question
    )
    app.router.add_get(
        "/v1/crew/owner/decision-cards", crew_api_decision_cards.api_list_decision_cards
    )
    app.router.add_get(
        "/v1/crew/owner/decision-cards/{card_id}", crew_api_decision_cards.api_read_decision_card
    )
    app.router.add_get(
        "/v1/crew/owner/decision-cards/{card_id}/pictures/{name}",
        crew_api_decision_cards.api_read_decision_card_picture,
    )
    app.router.add_post(
        "/v1/crew/owner/decision-cards/{card_id}/answer",
        crew_api_decision_cards.api_answer_decision_card,
    )
    # Twins of GET /api/artifacts, GET /api/artifacts/{slug}/versions and
    # GET /api/artifacts/{slug}/comments, for the machine owner alone
    # (crew_api_owner_artifacts).
    app.router.add_get(
        "/v1/crew/owner/artifacts", crew_api_owner_artifacts.api_owner_artifacts_list
    )
    app.router.add_get(
        "/v1/crew/owner/artifacts/{artifact_id}/versions",
        crew_api_owner_artifacts.api_owner_artifact_versions,
    )
    app.router.add_get(
        "/v1/crew/owner/artifacts/{artifact_id}/comments",
        crew_api_owner_artifacts.api_owner_artifact_comments,
    )
    # Twins of the Bot profile's routes (/api/members, /api/agents), for the machine owner alone
    # (crew_api_owner_bot_config).
    app.router.add_get("/v1/crew/owner/bots/{slug}", read_route(handlers.api_members))
    app.router.add_put(
        "/v1/crew/owner/bots/{slug}", register_route(handlers.api_kirocrew_agents_create)
    )
    app.router.add_patch(
        "/v1/crew/owner/bots/{slug}", update_route(handlers.api_kirocrew_agent_update)
    )
    app.router.add_delete(
        "/v1/crew/owner/bots/{slug}", delete_route(handlers.api_kirocrew_agent_delete)
    )
    app.router.add_post(
        "/v1/crew/owner/bots/{slug}/avatar",
        avatar_route(handlers.api_kirocrew_agent_avatar_upload),
    )
    # Wakes the Bot in its own chat, for the machine owner alone (crew_api_owner_bot_wake).
    app.router.add_post("/v1/crew/owner/bots/{slug}/wake", api_owner_bot_wake)
    # Whether the Bot's own chat moves, for the machine owner alone (crew_api_owner_bot_health).
    app.router.add_get("/v1/crew/owner/bots/{slug}/health", health_route())
    # Stop, then Reload session, on the Bot's own chat (crew_api_owner_bot_restart).
    app.router.add_post("/v1/crew/owner/bots/{slug}/restart", restart_route())
    # Reads of one Bot's own MCP servers, for the machine owner alone (crew_api_owner_bot_mcp): the
    # service behind /api/agents/{name}/capabilities, whose handler is the twin here.
    app.router.add_get(
        "/v1/crew/owner/bots/{slug}/mcp-servers",
        crew_api_owner_bot_mcp.list_route(api_member_capabilities),
    )
    app.router.add_get(
        "/v1/crew/owner/bots/{slug}/mcp-servers/{server}",
        crew_api_owner_bot_mcp.read_route(api_member_capabilities),
    )
    app.router.add_post(
        "/v1/crew/owner/bots/{slug}/mcp-servers",
        crew_api_owner_bot_mcp_write.create_route(api_member_capabilities),
    )
    app.router.add_patch(
        "/v1/crew/owner/bots/{slug}/mcp-servers/{server}",
        crew_api_owner_bot_mcp_write.update_route(api_member_capabilities),
    )
    app.router.add_delete(
        "/v1/crew/owner/bots/{slug}/mcp-servers/{server}",
        crew_api_owner_bot_mcp_write.delete_route(api_member_capabilities),
    )
    # Twins of the Goals tab's /api/members/{slug}/goals routes, for the machine owner
    # alone (crew_api_owner_goals).
    app.router.add_get(
        "/v1/crew/owner/bots/{slug}/goals",
        owner_goals_route("crew_api.owner_bots.goals.read", "api_member_goals_get"),
    )
    app.router.add_put(
        "/v1/crew/owner/bots/{slug}/goals/long-term",
        owner_goals_route("crew_api.owner_bots.goals.write", "api_member_goals_long_term"),
    )
    app.router.add_delete(
        "/v1/crew/owner/bots/{slug}/goals/items/{goal_id}",
        owner_goals_route("crew_api.owner_bots.goals.remove", "api_member_goals_goal_delete"),
    )
    app.router.add_post(
        "/v1/crew/owner/bots/{slug}/goals/items/{goal_id}/restore",
        owner_goals_route("crew_api.owner_bots.goals.restore", "api_member_goals_goal_restore"),
    )
    app.router.add_put(
        "/v1/crew/owner/bots/{slug}/goals/key-results",
        owner_goals_route("crew_api.owner_bots.key_results.write", "api_member_goals_key_results"),
    )
    app.router.add_delete(
        "/v1/crew/owner/bots/{slug}/goals/key-results/{kr_id}",
        owner_goals_route(
            "crew_api.owner_bots.key_results.remove", "api_member_goals_key_result_delete"
        ),
    )
    app.router.add_post(
        "/v1/crew/owner/bots/{slug}/goals/key-results/{kr_id}/restore",
        owner_goals_route(
            "crew_api.owner_bots.key_results.restore", "api_member_goals_key_result_restore"
        ),
    )
    # Twin of GET /api/cards/pending, and the owner's answer to one change card, for the
    # machine owner alone (crew_api_owner_cards).
    app.router.add_get("/v1/crew/owner/cards", owner_cards_list_route())
    app.router.add_post(
        "/v1/crew/owner/cards/{card_id}/decision",
        owner_cards_route(api_owner_card_decision, DECIDE_OPERATION),
    )
    # A closed list of gateway-wide settings, for the machine owner alone
    # (crew_api_owner_settings).
    app.router.add_get("/v1/crew/owner/settings", api_owner_settings_read)
    app.router.add_patch("/v1/crew/owner/settings", api_owner_settings_update)
    app.router.add_get("/v1/models", api_models)
    # One store for the Idempotency-Key of every Public POST that reads it.
    app[crew_api_idempotency.STORE_KEY] = crew_api_idempotency.IdempotencyStore()
    app.router.add_post("/v1/responses", api_responses)
    # One store for the four response routes: the records and the running turns.
    app[STORE_KEY] = ResponseStore()
    # Background app updates stop ended grants through the same live-turn store.
    if (state := app.get("state")) is not None:
        state._crew_api_response_store = app[STORE_KEY]
    app.router.add_get("/v1/responses/{response_id}", api_response_read)
    app.router.add_get("/v1/responses/{response_id}/input_items", api_response_input_items)
    app.router.add_post("/v1/responses/{response_id}/cancel", api_response_cancel)
    # One store for the conversations and for the turns ``/v1/responses`` runs in them.
    app[crew_api_conversations.CONVERSATIONS_KEY] = crew_api_conversations.ConversationStore()
    app.router.add_post("/v1/conversations", crew_api_conversations.api_conversation_create)
    app.router.add_get(
        "/v1/conversations/{conversation_id}", crew_api_conversations.api_conversation_read
    )
    app.router.add_post(
        "/v1/conversations/{conversation_id}", crew_api_conversations.api_conversation_update
    )
    app.router.add_delete(
        "/v1/conversations/{conversation_id}", crew_api_conversations.api_conversation_delete
    )
    app.router.add_get("/v1/conversations", api_conversation_list)
    app.router.add_get("/v1/conversations/{conversation_id}/items", api_conversation_items)
    # The conversation store holds the streams; a request waiting on one ends at shutdown.
    app.router.add_get("/v1/crew/events", api_events)
    app.on_startup.append(open_chat_turn_streams)
    # A chat's own streams, kept from the gateway before, are found once it starts.
    app.on_startup.append(open_chat_event_streams)
    # Before the instance streams close: a running wake's stream is marked lost first.
    app.on_shutdown.append(lose_running_wakes)
    app.on_shutdown.append(lose_owner_wakes)
    app.on_shutdown.append(lose_running_backgrounds)
    app.on_shutdown.append(close_event_waits)
    # Read only: the Owner approval routes above keep the records and answer them.
    app.router.add_get("/v1/crew/approvals", api_approval_list)
    app.router.add_get("/v1/crew/approvals/{approval_id}", api_approval_read)
    # The embed credential's one answer, and the embed page that holds it
    # (crew_api_embed): an app shows the page in a frame, the owner signs in there.
    # Its store is made here, with the route; the page's own routes are in the local
    # authorization slice, beside the other local routes outside /v1.
    app[crew_api_embed.STORE_KEY] = crew_api_embed.EmbedStore()
    app.router.add_post("/v1/crew/approvals/{approval_id}/decision", api_embed_decision)
    app.router.add_get("/v1/crew/capabilities", api_capabilities)
    app.router.add_get("/v1/crew/info", api_info)
    app.router.add_get("/v1/crew/grant", app_route(api_grant_self, GRANT_SELF_KEY))
    # No bearer and entry port only: an entry grant's secret buys its token here.
    app.router.add_post("/v1/crew/token", crew_api_entry_grants.api_token)
    app.router.add_get("/v1/crew/bots", api_bots)
    # Only an installed App's credential makes a Bot from its template (crew_api_bot_create).
    app.router.add_post("/v1/crew/bots", app_route(api_bot_create, BOT_CREATE_KEY))
    app.router.add_get("/v1/crew/bots/{bot_id}/goals", api_bot_goals)
    app.router.add_get("/v1/crew/bots/{bot_id}/reports", api_bot_reports)
    app.router.add_post("/v1/crew/bots/{bot_id}/wake", api_bot_wake)
    app.router.add_get(CHATS_PATH, api_chats)
    app.router.add_post(CHATS_PATH, api_chat_create)
    app.router.add_patch(CHAT_PATH, api_chat_edit)
    app.router.add_get(CHAT_ITEMS_PATH, api_chat_items)
    app.router.add_get(CHAT_STREAM_PATH, api_chat_stream)
    app.router.add_post(CHAT_MESSAGES_PATH, api_chat_message_send)
    app.router.add_post(CHAT_CLOSE_PATH, api_chat_close)
    app.router.add_post(CHAT_REOPEN_PATH, api_chat_reopen)
    app.router.add_post(CHAT_CANCEL_PATH, api_chat_turn_cancel)
    app.router.add_post(CHAT_CONTINUE_PATH, api_chat_continue)
    app.router.add_get(CHAT_QUEUE_PATH, api_chat_queue)
    app.router.add_delete(CHAT_QUEUED_PATH, api_chat_queue_delete)
    app.router.add_post(CHAT_RUN_QUEUED_PATH, api_chat_queue_run)
    # Bot messaging for the Bot page, owner only: a light table whose handlers
    # import crew_api_bot_messaging only once the preview is on.
    crew_api_bot_messaging_routes.register(app)
    app.router.add_get("/v1/crew/artifacts", api_artifact_list)
    app.router.add_post("/v1/crew/artifacts", api_artifact_create)
    app.router.add_get("/v1/crew/artifacts/{artifact_id}", api_artifact_read)
    app.router.add_patch("/v1/crew/artifacts/{artifact_id}", api_artifact_update)
    app.router.add_delete("/v1/crew/artifacts/{artifact_id}", api_artifact_delete)
    app.router.add_get("/v1/crew/artifacts/{artifact_id}/versions", api_artifact_versions)
    app.router.add_get("/v1/crew/artifacts/{artifact_id}/comments", api_artifact_comments_list)
    app.router.add_post("/v1/crew/artifacts/{artifact_id}/comments", api_artifact_comments_create)
    # Only an installed App's credential; a command id holds ``/`` (crew_api_github_commands).
    app.router.add_post(GITHUB_COMMAND_ROUTE, app_route(api_github_command, GITHUB_COMMAND_KEY))
    app.router.add_post("/v1/crew/knowledge/search", api_knowledge_search)
    app.router.add_post("/v1/crew/memory/recall", api_memory_recall)
    app.router.add_post("/v1/crew/notifications", api_notification_send)
    app.router.add_get("/v1/crew/inbound-webhooks", api_inbound_webhooks_list)
    app.router.add_post("/v1/crew/inbound-webhooks", api_inbound_webhook_create)
    app.router.add_delete("/v1/crew/inbound-webhooks/{webhook_id}", api_inbound_webhook_delete)
    app.router.add_post("/v1/crew/inbound-webhooks/{webhook_id}/rotate", api_inbound_webhook_rotate)
    # POST /v1/files and DELETE /v1/files/{file_id}, their store and its hourly sweep.
    crew_api_files.register(app)
    app.router.add_get("/v1/crew/workflows/runs", api_workflow_runs_list)
    app.router.add_post("/v1/crew/workflows/runs", api_workflow_runs_start)
    app.router.add_get("/v1/crew/workflows/runs/{run_id}", api_workflow_run_read)
    app.router.add_post("/v1/crew/workflows/runs/{run_id}/cancel", api_workflow_run_cancel)
    app.router.add_get("/v1/crew/schedules", api_schedule_list)
    app.router.add_post("/v1/crew/schedules", api_schedule_create)
    app.router.add_patch("/v1/crew/schedules/{schedule_id}", api_schedule_update)
    app.router.add_delete("/v1/crew/schedules/{schedule_id}", api_schedule_delete)
    app.router.add_post("/v1/crew/schedules/{schedule_id}/run", api_schedule_run)
    # A schedule's run is fired by the cron service, outside any request: it finds the
    # response and conversation stores here (crew_api_schedule_runs).
    if state is not None:
        setattr(
            state,
            RUNS_ATTR,
            ScheduleRuns(app[STORE_KEY], app[crew_api_conversations.CONVERSATIONS_KEY]),
        )
