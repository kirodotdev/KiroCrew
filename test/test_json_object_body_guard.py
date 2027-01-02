"""Every handler routed through the shared body guard answers 400, never 5xx.

``[]``, ``"s"``, ``5``, ``true`` and ``null`` are all VALID JSON, so
``await request.json()`` returns them happily -- and the ``.get()`` that every
one of these handlers performs next then raises ``AttributeError`` from OUTSIDE
the ``try`` that wrapped the parse. The result was a 500 for what is really
malformed client input.

This is enumerate-the-invariant coverage rather than one test per handler: the
table below is the list of handlers converted to
``_shared.read_bounded_json``, and it is the ratchet for the remaining sweep --
a handler converted in a later tranche gets a row here, and a row that stops
answering ``body_not_object`` fails by construction.

A later tranche must record its cap decision in ``_CAP_REGISTER`` below, which is
checked against the code: a converted call site that is not registered fails, and
a declared cap that disagrees with what the handler passes fails. Prose could not
stop ``max_bytes=None`` being copied along with a row; the register can.

Handlers are called directly with a minimal request stand-in. Going through the
router would drag in the owner-identity middleware and a real config load for
every row, and neither is the subject: the guard runs on the parsed body,
after those gates.
"""

from __future__ import annotations

import ast
import functools
import json
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers import _shared as shared
from kiro_crew.dashboard.handlers import agents as agents_mod

# Marked per-test rather than module-wide: the cap-register tests below are
# synchronous, and a module-wide asyncio mark warns on every one of them.

#: Valid JSON documents that are not objects. ``None`` is the JSON literal
#: ``null``, which is distinct from an absent body.
_NON_OBJECTS = ([], "a string", 5, 1.5, True, None)


class _Req:
    """The parts of ``web.Request`` the guard and these handlers read."""

    def __init__(self, payload, method: str = "POST"):
        self._payload = payload
        self.method = method
        self.headers: dict[str, str] = {}
        self.match_info: dict[str, str] = {}
        self.query: dict[str, str] = {}
        self.can_read_body = True
        self.charset = None
        # ``read_bounded_json`` refuses a body that does not DECLARE JSON with a
        # 415 before the shape guard runs, so a double that models a real client
        # has to carry the header one sends.
        self.content_type = "application/json"
        self.app = {"state": None}

    async def json(self):
        return self._payload


#: ``(handler, method)`` for each agents.py handler in this tranche. Every one
#: sits behind ``_require_owner``, neutralised by the fixture below.
_AGENTS_HANDLERS = [
    (agents_mod.api_agent_config, "PUT"),
    (agents_mod.api_default_agent, "PUT"),
    (agents_mod.api_capability_mcp_install, "POST"),
    (agents_mod.api_capability_mcp_uninstall, "POST"),
    (agents_mod.api_capability_skills_install, "POST"),
    (agents_mod.api_capability_skills_uninstall, "POST"),
]


@pytest.fixture
def _owner_allowed(monkeypatch):
    """Let the owner gate through so the body guard is what runs.

    The gate is a separate invariant with its own coverage in
    ``test_agents_endpoints_owner_auth.py``; leaving it armed here would answer
    403 to every row and the guard would never be reached.
    """

    async def _allow(_request, _operation):
        return None

    monkeypatch.setattr(agents_mod, "_require_owner", _allow)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler,method", _AGENTS_HANDLERS, ids=lambda v: getattr(v, "__name__", v)
)
@pytest.mark.parametrize("payload", _NON_OBJECTS, ids=repr)
async def test_non_object_body_is_400_not_500(handler, method, payload, _owner_allowed):
    resp = await handler(_Req(payload, method=method))
    assert resp.status == 400, f"{handler.__name__} on {payload!r}: expected 400"
    assert json.loads(resp.text)["code"] == "body_not_object"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler,method", _AGENTS_HANDLERS, ids=lambda v: getattr(v, "__name__", v)
)
async def test_unparseable_body_is_400_with_invalid_json(handler, method, _owner_allowed):
    """The other half of the contract: bad bytes stay ``invalid_json``.

    Without this, a guard that answered ``body_not_object`` for everything
    would satisfy the test above while losing the distinction clients switch on.
    """

    class _BadReq(_Req):
        async def json(self):
            raise ValueError("not json")

    resp = await handler(_BadReq(None, method=method))
    assert resp.status == 400
    assert json.loads(resp.text)["code"] == "invalid_json"


# ── The cap register ──────────────────────────────────────────────────────────
#
# ``read_bounded_json``'s byte cap is its original safety property: it bounds a
# body BEFORE decoding on a network-reachable surface. ``max_bytes=None`` opts
# out of it, and the docstring says that choice "is a real choice, not a default
# to inherit" -- but prose cannot stop the sweep copying ``None`` along with a
# row. So every call site's decision is RECORDED here and checked against the
# code: a conversion that is not registered fails, and a registered cap that
# disagrees with what the handler actually passes fails. An unexamined
# ``max_bytes=None`` therefore cannot land silently.

_UNBOUNDED_USER_CONTENT = (
    "body carries user content with no defensible maximum size (a file's "
    "contents, an export, a fetched document, a bundle)"
)
_CONTROL_FIELDS_CAP_PENDING = (
    "body is a fixed set of control fields and SHOULD take the default cap; "
    "left uncapped only to keep this tranche behaviour-preserving, because "
    "capping moves the site off request.json() onto the streaming read and "
    "every unit test mocking json for it must be refed. Cap it in the sweep."
)
_BOUNDED_BY_DEFAULT = "small fixed-shape payload on a strict-internal route"
_BOUNDED_EXPLICIT = "explicit per-route cap, larger than the shared default"
_BOUNDED_CONTROL_FIELDS = (
    "body is a fixed set of control fields (an identifier, a flag, a number, a "
    "short name), so the shared 64 KB ceiling is right and is applied"
)
_BOUNDED_SIZED_TO_BODY = (
    "body is a few short control fields, so a per-route cap sized to the largest "
    "legitimate body, below the shared default, is applied"
)
_CAP_REASONS = {
    _BOUNDED_SIZED_TO_BODY,
    _UNBOUNDED_USER_CONTENT,
    _CONTROL_FIELDS_CAP_PENDING,
    _BOUNDED_BY_DEFAULT,
    _BOUNDED_EXPLICIT,
    _BOUNDED_CONTROL_FIELDS,
}

#: ``module::handler`` -> (declared cap, why). Declared cap is ``"None"`` for an
#: opt-out, ``"<default>"`` for the shared 64 KB ceiling, or the literal
#: expression passed for a per-route cap.
_CAP_REGISTER: dict[str, tuple[str, str]] = {
    # An attach-route body: an app, a destination, a port, a label, a flag and a sentence
    # id, so 4 KiB is the cap (every attach route reads it through ``_body``).
    "handlers_hosts_attach.py::_body": ("_MAX_BODY_BYTES", _BOUNDED_SIZED_TO_BODY),
    # An owner action's request (a tool name, a kind and its small arguments, a wait),
    # a grant (an app, a kind, a scope, its terms) and a revoke (an id, or an app and a
    # kind): 16 KiB is above the 4 KiB envelope cap of the request's arguments.
    "handlers/owner_actions.py::api_owner_action_request": (
        "_MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    "handlers/owner_actions.py::api_owner_action_grant": (
        "_MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    "handlers/owner_actions.py::api_owner_action_revoke": (
        "_MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # Pre-existing capped sites -- the bounded read's live consumers.
    "chat_pins.py::api_chat_pins_create": ("<default>", _BOUNDED_BY_DEFAULT),
    # One field: a title of at most 200 characters, or a language model's id.
    "crew_api_chat_edit.py::_edit": ("BODY_MAX", _BOUNDED_SIZED_TO_BODY),
    # Every milestones POST body is an id, an action and a surface name.
    "milestones_api.py::_body": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # A checklist tick is one task id and one boolean, so the shared default
    # ceiling is far above any legitimate body.
    "chat_todo.py::api_chat_slot_todo": ("<default>", _BOUNDED_BY_DEFAULT),
    # Mate's one-line Global preference: a short sentence, so a 4 KB cap
    # is well above any legitimate body and far below the shared default.
    # A thread reply is one text field (capped at 32 KiB by the handler) plus a
    # slot key, so the shared default ceiling is the right one.
    "chat_threads.py::api_chat_thread_reply": ("<default>", _BOUNDED_BY_DEFAULT),
    # A merge-back is one summary (capped at 4000 characters by the handler) and
    # one message id, so the shared default ceiling is the right one.
    "chat_merge_back.py::api_chat_slot_merge_back": ("<default>", _BOUNDED_BY_DEFAULT),
    # Voice config is a flat set of short scalars (provider name, voice name,
    # rate, paths) and voice synthesis takes one reply's text, which the panel
    # already truncates well below the shared default. Neither has a legitimate
    # body anywhere near 64 KB, so the default cap is the right one and there is
    # nothing route-specific to own elsewhere.
    "chat_voice.py::api_voice_config": ("<default>", _BOUNDED_BY_DEFAULT),
    "chat_voice.py::api_voice_synthesize": ("<default>", _BOUNDED_BY_DEFAULT),
    "chat_voice.py::api_voice_cancel": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/feedback.py::api_feedback_submit": ("<default>", _BOUNDED_BY_DEFAULT),
    # One sign-in link token, well under a kilobyte, so 8 KiB is far above any
    # legitimate body.
    "handlers/auth_mobile.py::api_auth_mobile_link_status": (
        "_STATUS_BODY_MAX_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # The live-target cutover takes a path, two flags and an optional staged path;
    # a removal lease call takes one path or one token. Both read at 32 KiB: two paths
    # of up to 4096 characters, JSON-escaped, and two flags.
    "handlers/gateway_cutover.py::api_gateway_cutover": ("_MAX_BODY_BYTES", _BOUNDED_SIZED_TO_BODY),
    "handlers/gateway_cutover.py::api_gateway_restore": ("_MAX_BODY_BYTES", _BOUNDED_SIZED_TO_BODY),
    "handlers/gateway_cutover.py::_lease_field": ("_MAX_BODY_BYTES", _BOUNDED_SIZED_TO_BODY),
    # One diagram source, read under the default body cap.
    "handlers/plantuml_render.py::api_plantuml_svg": ("<default>", _BOUNDED_BY_DEFAULT),
    "handlers/redaction.py::api_redaction_allow_host": ("_MAX_BODY", _BOUNDED_BY_DEFAULT),
    # A control click is one short closed name, so 256 bytes is far above any
    # legitimate body.
    # One app view: a short app name and three closed fields.
    "handlers/telemetry_app_view.py::api_app_view": ("_MAX_BODY_BYTES", _BOUNDED_BY_DEFAULT),
    # One first-run step: two short closed names.
    "handlers/telemetry_onboarding_step.py::api_onboarding_step": (
        "_MAX_BODY_BYTES",
        _BOUNDED_BY_DEFAULT,
    ),
    "handlers/telemetry_ui_control.py::api_ui_control_clicked": (
        "_MAX_BODY_BYTES",
        _BOUNDED_BY_DEFAULT,
    ),
    # The owner's YOLO acknowledgement: one boolean, so 1 KB is far above any body.
    "handlers/yolo_ack.py::api_yolo_ack_put": ("_MAX_JSON_BYTES", _BOUNDED_BY_DEFAULT),
    "messaging_api/agent_push.py::api_notification_agent_push": (
        "<default>",
        _BOUNDED_BY_DEFAULT,
    ),
    "messaging_api/agent_push.py::api_notification_agent_dismiss": (
        "<default>",
        _BOUNDED_BY_DEFAULT,
    ),
    "handlers/notifications_push.py::api_push_notification": (
        "<default>",
        _BOUNDED_BY_DEFAULT,
    ),
    "handlers/notifications_push.py::api_push_subscribe": (
        "<default>",
        _BOUNDED_BY_DEFAULT,
    ),
    "handlers/notifications_push.py::api_push_unsubscribe": (
        "<default>",
        _BOUNDED_BY_DEFAULT,
    ),
    # An app's own-note ack: an app name and one note id.
    "handlers/notifications_push.py::api_own_notification_ack": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "handlers/messaging.py::api_teams_activity": (
        "TEAMS_MAX_ACTIVITY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # The live card's control posts (visibility, ack, claim, release, one input
    # event, reopen, close): small fixed-shape bodies, so the route keeps a 4 KiB
    # cap of its own, well under the shared default. The input event alone passes a
    # larger one (``_MAX_EVENT_BODY_BYTES``), sized to the longest paste it takes.
    "handlers/browser_live.py::_run": ("max_bytes", _BOUNDED_EXPLICIT),
    # The desktop live view's posts (visibility, ack): a session key, a client id
    # and one flag or frame number, so the route caps the body at 4 KiB.
    "handlers/computer_use_live.py::_run": ("_MAX_BODY_BYTES", _BOUNDED_EXPLICIT),
    # The desktop agent's ask: one `new` flag, so the route caps the body at 4 KiB.
    "handlers/computer_use_desktop_agent.py::api_desktop_agent_ask": (
        "MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # The desktop agent's summon: one `new` flag, so the same 4 KiB cap.
    "handlers/computer_use_desktop_agent.py::api_desktop_agent_summon": (
        "MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # The desktop agent's open_in_app: one target of at most 256 characters, so the
    # route caps the body at 4 KiB.
    "handlers/desktop_agent_sessions_routes.py::api_desktop_agent_open_in_app": (
        "MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # The desktop agent's screen_draw: at most 24 items of 200 points or a text each, so the
    # route caps the body at 256 KiB.
    "handlers/desktop_agent_screen_routes.py::api_desktop_agent_screen_draw": (
        "MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    "handlers/desktop_agent_screen_routes.py::_clear": (
        "<default>",
        _BOUNDED_BY_DEFAULT,
    ),
    # The panel's answer to an open: an id and one flag, so the same 4 KiB cap.
    "handlers/desktop_agent_sessions_routes.py::api_desktop_agent_opened": (
        "MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # The duplex voice provider picked by name, so the same 4 KiB cap.
    "handlers/desktop_agent_voice.py::api_voice_provider_put": (
        "MAX_BODY_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # An app page's media button: a session key, an action and one number, so the
    # route caps the body at 1 KiB, well under the shared default.
    "handlers/browser_media.py::api_browser_media": ("_MAX_BODY_BYTES", _BOUNDED_EXPLICIT),
    # A quick-ask answer: an id, an action and at most a few values of 1 KiB each,
    # so the route caps the body at 8 KiB, well under the shared default.
    "handlers/browser_ask.py::api_browser_ask_answer": (
        "qa.ANSWER_BODY_MAX",
        _BOUNDED_EXPLICIT,
    ),
    # Both mediated-secret routes (the capability claim and the request) admit through
    # ``_admit``. A mediated request carries the agent's own body, headers and query, so
    # it gets the 1 MiB cap the MCP stub refuses past before sending, read before decode.
    "handlers/mediated_secrets.py::_admit": (
        "mediated_request_capability.MAX_REQUEST_PAYLOAD_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # The UI-preference backup stores values up to MAX_VALUE_BYTES (64 KB) and a
    # document up to MAX_TOTAL_BYTES, so the shared 64 KB default -- exactly one
    # legal value, with no room for the JSON envelope -- would 413 a patch the
    # store itself accepts. The cap is owned in kiro_crew/ui_prefs.py beside the
    # limits it has to cover, so the two cannot drift apart again.
    "handlers/ui_prefs.py::api_ui_prefs": ("MAX_REQUEST_BYTES", _BOUNDED_EXPLICIT),
    # A browser-built download: one artifact export, at most the largest stored
    # artifact plus the export around it, with room for JSON escaping.
    "handlers/artifact_download.py::api_stash_artifact_download": (
        "_MAX_REQUEST_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # Installed exact-read keys allow 32,768 characters. Escaped astral characters
    # need 12 JSON bytes each; 512 KiB covers those keys plus the control envelope.
    "handlers/prompts_skill_catalog.py::api_skills": ("512 * 1024", _BOUNDED_EXPLICIT),
    # A remote file save carries the file (capped at MAX_WRITE_BYTES by the
    # worker) and the text the editor opened, for the change check, plus the path.
    "handlers/session_environments.py::api_chat_slot_environment_file_put": (
        "2 * MAX_WRITE_BYTES + 8192",
        _BOUNDED_EXPLICIT,
    ),
    # A session's environment binding is one profile id, so 4 KB is ample.
    "handlers/session_environments.py::api_chat_slot_environment_put": (
        "4096",
        _BOUNDED_EXPLICIT,
    ),
    # Moving a tool call to the background takes one tool-call id (at most 256
    # characters), so 4 KB is ample.
    "handlers/background_tasks.py::api_background_task_move": ("4096", _BOUNDED_SIZED_TO_BODY),
    "handlers/background_tasks.py::api_background_task_cancel_all": (
        "4096",
        _BOUNDED_SIZED_TO_BODY,
    ),
    # agents.py tranche.
    "agent_admin/agent_config.py::api_agent_config": ("None", _UNBOUNDED_USER_CONTENT),
    "agent_admin/default_agent.py::api_default_agent": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "agent_admin/capabilities.py::api_capability_mcp_install": (
        "None",
        _CONTROL_FIELDS_CAP_PENDING,
    ),
    "agent_admin/capabilities.py::api_capability_mcp_uninstall": (
        "None",
        _CONTROL_FIELDS_CAP_PENDING,
    ),
    "agent_admin/capabilities.py::api_capability_skills_install": (
        "None",
        _CONTROL_FIELDS_CAP_PENDING,
    ),
    "agent_admin/capabilities.py::api_capability_skills_uninstall": (
        "None",
        _CONTROL_FIELDS_CAP_PENDING,
    ),
    # memory.py tranche.
    # Memory provider control routes: a mode and an id, a move's two ids and its
    # options, or a provider id, so the shared 64 KB ceiling is far above any
    # legitimate body.
    "handlers/memory_provider.py::api_memory_provider_put": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/memory_provider_migrations.py::api_memory_provider_migrations": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "handlers/memory_provider.py::api_memory_provider_conformance": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # A benchmark run or eval-set request: suite and provider ids, cut-offs, budgets
    # and an acknowledgement per provider, far under the shared 64 KB ceiling.
    "handlers/memory_provider_bench.py::_body": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # One item: a ``document`` carries up to 64,000 characters, which escaping can
    # grow to 768 KB, so the handler owns a 1 MiB cap beside the contract caps.
    "handlers/memory_provider.py::api_memory_provider_item": (
        "MAX_ITEM_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    "handlers/memory_provider.py::api_memory_provider_items_create": (
        "MAX_ITEM_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    "handlers/memory.py::api_memory_preferences": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/memory.py::api_memory_projects": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/memory.py::api_memory_history": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/memory.py::api_memory_import": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/memory.py::api_memory_semantic_write": ("None", _UNBOUNDED_USER_CONTENT),
    # The forget body is two strings: a key and the stored value it expects,
    # which the store caps at 4 KB, so the shared default ceiling is ample.
    "handlers/memory.py::api_memory_semantic_delete": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/memory.py::api_memory_settings": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/memory.py::api_memory_consolidate": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/memory.py::api_memory_promote": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/memory_embeddings.py::api_memory_embedding_model": (
        "None",
        _CONTROL_FIELDS_CAP_PENDING,
    ),
    # Member memory control routes retain the shared bound. Corrections and
    # selected record batches use their explicit limits for user-authored text.
    "handlers/memory_admin.py::api_memory_retired_restore": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/memory_admin.py::api_memory_restore_cancel": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/memory_admin.py::api_memory_backup": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/memory_admin.py::api_memory_restore": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/memory_edit.py::_bulk": ("512 * 1024", _BOUNDED_EXPLICIT),
    "handlers/memory_edit.py::api_memory_records_refresh": ("512 * 1024", _BOUNDED_EXPLICIT),
    # A graph box select's disc boxes: five numbers per disc, a few thousand discs.
    "handlers/memory_edit.py::api_memory_records": ("_RECORDS_BODY_BYTES", _BOUNDED_EXPLICIT),
    "handlers/memory_graph_layout_api.py::api_memory_graph_select": (
        "SELECT_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    "handlers/memory_member.py::api_memory_seed": ("16384", _BOUNDED_EXPLICIT),
    "handlers/memory_copy_jobs.py::api_memory_copy_job_start": ("512 * 1024", _BOUNDED_EXPLICIT),
    "handlers/memory_copy_jobs.py::_job_body": ("4096", _BOUNDED_EXPLICIT),
    # knowledge.py -- the 9 sites that moved off the deleted duplicate helper.
    "handlers/knowledge_library.py::preview_search": (
        "_PREVIEW_SEARCH_MAX_BYTES",
        _BOUNDED_SIZED_TO_BODY,
    ),
    "handlers/knowledge_library.py::update_item": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/knowledge_sources.py::add_source": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/knowledge_sources.py::rename_source": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/knowledge_sources.py::retry_file": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/knowledge_sources.py::skip_file": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/knowledge_ingest.py::ingest_text": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/knowledge_bundles.py::import_bundle": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/knowledge_embeddings.py::batch_embed_items": ("None", _CONTROL_FIELDS_CAP_PENDING),
    "handlers/knowledge_agent_context.py::add_agent_document_route": (
        "None",
        _UNBOUNDED_USER_CONTENT,
    ),
    "handlers/knowledge_agent_context.py::agent_remove_source": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "handlers/knowledge_agent_context.py::agent_search": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # ---- tranche 2 ----
    # taskrunner.py: the control-field endpoints TAKE the cap rather than
    # deferring it, which is what tranche 1 could not do without rewriting its
    # handlers' mocked-json test harness. Its own harness is updated to match.
    "handlers/taskrunner.py::api_taskrunner_cancel": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/taskrunner.py::api_taskrunner_rename": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/taskrunner.py::api_taskrunner_retry": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/taskrunner.py::api_taskrunner_execute_plan": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # taskrunner.py: these carry a spec, a plan, or a free-text prompt.
    # ``start`` looks like a path field, but its documented contract is
    # ``{"spec": "path"}`` OR ``{"spec": "__inline__:<whole spec>"}`` -- the
    # inline form puts an entire spec in the body, so capping it would 413 a
    # large spec that works today.
    "handlers/taskrunner.py::api_taskrunner_start": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/taskrunner.py::api_taskrunner_update_task": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/taskrunner.py::api_taskrunner_plan": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/taskrunner.py::api_taskrunner_update_plan": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/taskrunner.py::api_taskrunner_from_chat": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/taskrunner.py::api_taskrunner_refine": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/taskrunner.py::api_taskrunner_refine_answer": (
        "None",
        _UNBOUNDED_USER_CONTENT,
    ),
    # chat_tags.py and chat_tags_vocabulary.py: every payload is a tag/column
    # identifier, a short name (already truncated at _NAME_MAX), or an id array -- all capped.
    "chat_tags_vocabulary.py::api_chat_tag_create": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags_vocabulary.py::api_chat_tag_adopt": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags_vocabulary.py::api_chat_tag_update": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags.py::api_chat_slot_tags": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags.py::api_chat_tag_column_create": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags.py::api_chat_tag_column_update": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags.py::api_chat_tag_columns_reorder": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_tags.py::api_chat_slot_drop": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/chat_steering.py::api_chat_slot_steering_switch": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # One value id of at most 64 characters.
    "handlers/chat_workflow_launch.py::api_chat_slot_workflow_launch": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # chat_folders_routes.py: the reorder endpoint carries a bounded list of folder
    # ids and integer orders, capped at the folder ceiling, so it takes a
    # per-route byte ceiling sized from that entry budget rather than the
    # shared default (a max-size flat-tree reorder exceeds 64 KB).
    "chat_folders_routes.py::api_chat_folder_reorder": (
        "_MAX_REORDER_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # The two mute toggles (mutes_opened, muted) share one body that carries a
    # boolean and an optional expected_created stamp -- a fixed set of control
    # fields, so the shared default cap is right.
    "chat_folders.py::_toggle_slot_user_flag": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # The pinned-session reorder carries a bounded list of slot keys, sized
    # from the key-count and key-length ceilings in pinned_session_order.
    "chat_folders.py::api_chat_pinned_order": (
        "_MAX_PINNED_ORDER_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # The manual session order carries one bounded list of slot keys (a seed's
    # keys or a move's seat), sized from the same store ceilings.
    "chat_manual_order.py::api_chat_manual_order": (
        "_MAX_MANUAL_ORDER_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # ---- tranche 3 ----
    # chat_handlers.py and its chat_api owners: control-field slot mutations take
    # the cap; the sites that carry a chat message, queued-edit text, follow-up
    # prompts, or injected context/note content stay uncapped.
    "chat_api/chat_send.py::_api_chat_send": ("None", _UNBOUNDED_USER_CONTENT),
    # The same body once more, after the chat refused it: read once already.
    "desktop_run.py::settle": ("None", _UNBOUNDED_USER_CONTENT),
    "chat_api/slot_create.py::api_chat_slot_create": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # A hub's decision on a remote work item: one string, capped by the store.
    "handlers/remote_work_item.py::api_chat_slot_work_item_patch": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # A hub's batch read: at most 32 items, each a slot key, 16 event ids, a stamp
    # and a digest, all capped by the route itself, well under the default.
    "handlers/remote_work_items_pull.py::api_chat_work_items_pull": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "chat_api/continue_turn.py::api_chat_slot_end_wait": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/turn_stop.py::api_chat_slot_interrupt": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/prompt_queue.py::api_chat_slot_queue_edit": ("None", _UNBOUNDED_USER_CONTENT),
    "chat_api/prompt_queue.py::api_chat_slot_queue_reorder": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "queue_edit_hold.py::api_chat_slot_queue_editing": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/prompt_queue.py::api_chat_slot_steer_retract": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_repair.py::api_chat_slot_reset_conversation": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "chat_api/slot_lifecycle.py::api_chat_slots_cleanup": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_folder_cleanup.py::api_chat_folders_cleanup": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/agent_switch.py::api_chat_slot_agent": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_model.py::api_chat_slot_model": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_model.py::api_chat_slots_model": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # The Settings follow-default confirm carries one field: the count's 64-hex digest.
    "chat_follow_default.py::api_chat_slots_follow_default": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "chat_api/slot_effort.py::api_chat_slot_reasoning_effort": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # The ultracode and Fast mode routes share one writer, which reads the body.
    "chat_api/slot_effort.py::_write_session_switch": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_effort.py::api_chat_slot_approve_for_me": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "chat_api/session_relaunch.py::api_chat_slot_workspace": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/session_relaunch.py::api_chat_slot_project": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_settings.py::api_chat_slot_turn_timeout": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/project_lists.py::api_favorite_project_add": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/followup_card.py::api_chat_slot_followup": ("None", _UNBOUNDED_USER_CONTENT),
    "chat_api/resume.py::api_chat_slot_resume": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_approval.py::api_chat_mode": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # The All chats pill and the YOLO scope: one mode or scope word and a slot key.
    "mode_scope.py::api_all_chats_mode": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "mode_scope.py::api_yolo_scope": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # One session key: the transcript that ``get_chat_session`` is about to read.
    "shared_conversation.py::history_read_answer": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/slot_approve.py::api_chat_slot_approve": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # An ask answer is at most MAX_TOOL_RESULT_CHARS (8000) of answer text plus an
    # ask id, checked again by _parse_answer_body, so the shared 64 KB default sits
    # far above any legitimate body.
    "handlers/slot_question.py::_read_body": ("<default>", _BOUNDED_BY_DEFAULT),
    # An MCP elicitation answer: two ids, an action and at most PROPERTIES_MAX
    # form values of up to STRING_VALUE_MAX_CHARS each -- a form the card drew
    # must be answerable, so the cap is sized from those bounds.
    "handlers/chat_elicitation.py::api_chat_slot_elicitation": (
        "ELICITATION_BODY_MAX_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # The machine owner's answer to the same form through the Crew API.
    "crew_api_decision_cards.py::_answer": ("BODY_MAX", _BOUNDED_EXPLICIT),
    "crew_api_questions.py::answer_question": ("ELICITATION_BODY_MAX_BYTES", _BOUNDED_EXPLICIT),
    "chat_api/slot_settings.py::api_chat_slot_color": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "chat_api/pending_context.py::api_chat_slot_context": ("None", _UNBOUNDED_USER_CONTENT),
    "chat_api/slot_note.py::api_chat_slot_note": ("None", _UNBOUNDED_USER_CONTENT),
    # handlers/mcp.py and its owners: identifier/flag mutations take the cap; a full
    # server config (PUT detail) and per-server toolOverrides maps (apply) do not.
    "handlers/mcp_probe.py::api_mcp_quarantine_clear": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # a profile name and one line of why
    "handlers/aws_access.py::api_aws_access": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # the reviewed version's signature
    "handlers/config_pending.py::_resolve": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # when the loss was found, and the version the owner was shown
    "handlers/bots_missing.py::_asked": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # an op, one entry of at most 2,000 characters and an id
    "handlers/pinned_memory.py::api_pinned_memory": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # an id, a verdict and one more id, each at most 600 characters
    "handlers/memory_rate.py::api_memory_rate": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # one ``submit_result`` call's arguments: a structured result held to
    # MAX_REPLY_BYTES (1 MiB) of UTF-8, which the tool posts ASCII-escaped
    "handlers/crew_api_turn_result.py::api_crew_api_turn_result": (
        "_MAX_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # one text of a chat message
    "crew_api_chat_send.py::_send": ("BODY_MAX", _BOUNDED_EXPLICIT),
    # one ``ref``, a string of at most 64 characters
    "crew_api_owner_bot_wake.py::_wake": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # one response id; the bound is the message route's
    "crew_api_chat_cancel.py::_cancel": ("BODY_MAX", _BOUNDED_EXPLICIT),
    # empty or an empty object: every field is refused
    "crew_api_owner_bot_restart.py::_restart": ("BODY_MAX", _BOUNDED_EXPLICIT),
    # a revision, a server name, one server entry and a list of tool names
    "crew_api_owner_bot_mcp_write.py::_body": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # an empty object
    "crew_api_chat_queue.py::_run": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # an action, a person, a role or one line of at most 200 characters, line numbers
    "handlers/permissions.py::api_slack_permissions": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # an op, a text of at most 2,000 characters, a time rule, an id and the call's own args
    "handlers/automation.py::api_automation": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # empty or an empty object: every field is refused
    "crew_api_chat_create.py::_create": ("BODY_MAX", _BOUNDED_EXPLICIT),
    # an app's create: a Bot id and a title; BODY_MAX is the shared 64 KB
    "crew_api_app_chats.py::create": ("BODY_MAX", _BOUNDED_CONTROL_FIELDS),
    # a label, a target, an instruction of at most 2,000 characters and one switch
    "crew_api_inbound_webhooks.py::_body": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/mcp.py::api_mcp_toggle": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # a folder, one of two file names, a server name and one server entry
    "handlers/mcp_project_file.py::api_mcp_project_file": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # a name, one address, a key of at most 4096 characters and one switch
    "handlers/mcp_sources.py::api_mcp_source_add": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/mcp_sources.py::api_mcp_source_update": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # A server name and one client secret of at most 4096 characters, JSON-escaped.
    "handlers/mcp_client_secret.py::_request": ("_MAX_BODY_BYTES", _BOUNDED_SIZED_TO_BODY),
    "handlers/mcp.py::api_mcp_toggle_tool": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/mcp.py::api_mcp_toggle_all": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/mcp.py::api_mcp_remove": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/mcp.py::api_mcp_server_detail": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/mcp.py::_do_mcp_apply": ("_MCP_APPLY_MAX_BODY_BYTES", _BOUNDED_EXPLICIT),
    "handlers/mcp_gateway_routes.py::api_mcp_gateway_enable": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "handlers/mcp_gateway_stubs.py::api_mcp_gateway_set_stub": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "handlers/mcp_gateway_stubs.py::api_mcp_gateway_server_launches": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    # handlers/cron.py's owners: create/update carry the job's full agent message,
    # whose MAX_CRON_MESSAGE character bound can exceed the shared 64 KB
    # default in multibyte UTF-8 -- so they take a per-route ceiling sized to
    # the field bound; everything else is ids and flags.
    "handlers/cron_jobs.py::api_crons_create": ("_MAX_CRON_BODY_BYTES", _BOUNDED_EXPLICIT),
    "handlers/cron_jobs.py::api_cron_tools": ("_MAX_CRON_BODY_BYTES", _BOUNDED_EXPLICIT),
    "handlers/cron_jobs.py::api_cron_batch_delete": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_jobs.py::api_cron_update": ("_MAX_CRON_BODY_BYTES", _BOUNDED_EXPLICIT),
    "handlers/cron_jobs.py::api_cron_enable": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_runs.py::api_cron_ack": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_lessons.py::api_lessons_create": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_lessons.py::api_lessons_delete": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_lessons.py::api_lessons_update": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_lessons.py::api_lessons_trigger": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/agent_spec_pins.py::api_agent_spec_pin_write": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_board.py::api_cron_folders_create": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/cron_board.py::api_cron_folders_update": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # handlers/workflows.py: workflow bodies carry a script source or a
    # free-form intent/input, so only promote (fixed metadata) and update from a
    # run (a definition ref, a revision and the previewed digest) take the cap.
    "handlers/workflows.py::api_workflow_definitions_create": (
        "None",
        _UNBOUNDED_USER_CONTENT,
    ),
    "handlers/workflows.py::api_workflow_definition_update": (
        "None",
        _UNBOUNDED_USER_CONTENT,
    ),
    "handlers/workflows.py::api_workflow_definition_run": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/workflows.py::api_workflow_definition_apps": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/workflows.py::api_workflow_author": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/workflows.py::api_workflow_run": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/workflows.py::api_workflow_run_intent": ("None", _UNBOUNDED_USER_CONTENT),
    "handlers/workflows.py::api_workflow_run_promote": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "handlers/workflows.py::api_workflow_run_update_definition": (
        "<default>",
        _BOUNDED_CONTROL_FIELDS,
    ),
    "handlers/workflows.py::api_workflow_run_rerun": ("None", _UNBOUNDED_USER_CONTENT),
    # handlers/files.py and its file_api owners: bodies name paths and routing
    # fields -- the file bytes travel in api_file_write's body, which is the one
    # uncapped site.
    "file_api/desktop.py::api_reveal_path": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "file_api/outbox.py::api_outbox_notify": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "file_api/channel_upload.py::api_slack_upload_file": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "file_api/channel_upload.py::api_channel_upload_file": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "file_api/workspaces.py::api_workspaces_create": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "file_api/workspaces.py::api_workspaces_update": ("<default>", _BOUNDED_CONTROL_FIELDS),
    "file_api/editor.py::api_file_write": ("None", _UNBOUNDED_USER_CONTENT),
    # a root path and a query the handler caps at 200 characters
    "file_api/grep.py::api_file_grep": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # a capped list of paths, each a FILE_READ_SCHEMA path
    "file_api/pinned_io.py::api_file_kinds": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # the dashboard toggles and numbers, plus a favorites save's two lists
    # (the new one and its base), each sized to the largest the validator accepts
    "file_api/dashboard_config.py::api_dashboard_config": (
        "_MAX_BODY_BYTES + 2 * SESSION_FAVORITES_MAX_JSON_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # a parent directory and one folder name
    "file_api/browse.py::api_browse_create_dir": ("<default>", _BOUNDED_CONTROL_FIELDS),
    # The four module-local body guards, which read through the helper.
    # A channel message carries user prose and these routes never had a cap below
    # client_max_size; adding one would be a new limit, not this convergence.
    "handlers_channel.py::_json_object": ("None", _UNBOUNDED_USER_CONTENT),
    # Hook/webhook control fields, capped at the external webhook's own ceiling.
    "handlers/hooks_webhook_intake.py::_json_object": ("_HOOK_BODY_MAX_BYTES", _BOUNDED_EXPLICIT),
    "handlers/webhook_connections.py::api_webhook_token_rotate": (
        "hooks._HOOK_BODY_MAX_BYTES",
        _BOUNDED_EXPLICIT,
    ),
    # A trash selection of up to _MAX_SELECTION uids, sized from the uid grammar.
    "handlers/session_storage.py::_json_body": ("_MAX_BODY_BYTES", _BOUNDED_EXPLICIT),
    # Artifact content (25 MiB) plus envelope: the module's existing cap, which
    # now bounds what is allocated rather than only what is accepted.
    "handlers/artifacts_parts/route_plumbing.py::_read_json_body": (
        "_MAX_BODY_BYTES",
        _BOUNDED_EXPLICIT,
    ),
}

_DASHBOARD_DIR = Path(shared.__file__).resolve().parent.parent

#: How many rows currently ship uncapped while their body is a fixed set of
#: control fields -- i.e. endpoints whose register entry says they SHOULD take
#: the default cap, deferred only to keep this tranche behaviour-preserving.
#:
#: This number is a RATCHET, in the same shape as the repo's error-code and
#: coverage baselines: it may SHRINK as a later tranche applies those caps, and
#: it may never grow. Recording the decision (above) is what stops an unexamined
#: ``max_bytes=None`` from landing; this is what stops the recorded debt from
#: quietly becoming permanent, because otherwise the sweep could finish with
#: every one of these endpoints still unbounded and nothing would fail. The
#: 64 KB bound is the helper's original safety property, so
#: "recorded" is not the same as "handled".
_CAP_PENDING_CEILING = 13


@functools.lru_cache(maxsize=1)
def _call_sites() -> dict[str, str]:
    """``module::handler`` -> the ``max_bytes`` expression actually passed."""
    found: dict[str, str] = {}
    for path in sorted(_DASHBOARD_DIR.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        if "read_bounded_json(" not in src:
            continue
        tree = ast.parse(src)
        funcs = [
            n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "read_bounded_json"
            ):
                continue
            owner = None
            for fn in funcs:
                if fn.lineno <= node.lineno <= (fn.end_lineno or fn.lineno):
                    if owner is None or fn.lineno > owner.lineno:
                        owner = fn
            kw = {k.arg: ast.unparse(k.value) for k in node.keywords}
            rel = path.relative_to(_DASHBOARD_DIR).as_posix()
            found[f"{rel}::{getattr(owner, 'name', '?')}"] = kw.get("max_bytes", "<default>")
    return found


class TestCapRegister:
    def test_the_register_is_not_vacuous(self) -> None:
        # A refactor that moved or renamed the helper would otherwise empty the
        # scan and make every assertion below pass by finding nothing.
        assert len(_call_sites()) >= 25
        # The chat_api owners composed into chat_handlers hold call sites too.
        assert sum(key.startswith("chat_api/") for key in _call_sites()) >= 3

    def test_every_call_site_records_a_cap_decision(self) -> None:
        unregistered = sorted(set(_call_sites()) - set(_CAP_REGISTER))
        assert not unregistered, (
            "these read_bounded_json call sites record no cap decision -- add a "
            "row with a reason rather than inheriting max_bytes=None: "
            f"{unregistered}"
        )

    def test_no_register_row_outlives_its_call_site(self) -> None:
        stale = sorted(set(_CAP_REGISTER) - set(_call_sites()))
        assert not stale, f"register rows with no matching call site: {stale}"

    def test_declared_cap_matches_the_code(self) -> None:
        mismatches = {
            key: (declared, actual)
            for key, (declared, _why) in _CAP_REGISTER.items()
            if (actual := _call_sites().get(key)) is not None and actual != declared
        }
        assert not mismatches, f"declared cap disagrees with the code: {mismatches}"

    def test_every_reason_is_one_of_the_documented_ones(self) -> None:
        bad = {k: why for k, (_c, why) in _CAP_REGISTER.items() if why not in _CAP_REASONS}
        assert not bad, f"rows citing an undocumented reason: {sorted(bad)}"

    def test_the_bounded_read_still_has_live_consumers(self) -> None:
        # The point of the register: if the sweep converts everything to None,
        # the cap becomes an opt-in nobody exercises. This fails when the last
        # bounded consumer disappears.
        bounded = [k for k, v in _call_sites().items() if v != "None"]
        assert len(bounded) >= 5, f"only {len(bounded)} bounded call site(s) left"

    def test_the_pending_cap_debt_only_shrinks(self) -> None:
        """The deferred caps are a ratchet, not a permanent state.

        Recording a cap decision stops an unexamined ``max_bytes=None`` from
        landing, but on its own it would let the sweep finish with every
        control-field endpoint still unbounded -- the decision would be written
        down and never acted on. So the count is pinned: a later tranche that
        applies a cap must lower ``_CAP_PENDING_CEILING`` with it, and one that
        adds a new deferral fails here instead of growing the debt silently.
        """
        pending = sorted(
            key for key, (_cap, why) in _CAP_REGISTER.items() if why == _CONTROL_FIELDS_CAP_PENDING
        )
        assert len(pending) <= _CAP_PENDING_CEILING, (
            f"{len(pending)} endpoints now defer their cap, over the ceiling of "
            f"{_CAP_PENDING_CEILING}. Apply the cap instead of deferring another "
            f"one: {pending}"
        )
        assert len(pending) == _CAP_PENDING_CEILING, (
            f"only {len(pending)} endpoints still defer their cap, below the "
            f"ceiling of {_CAP_PENDING_CEILING} -- lower _CAP_PENDING_CEILING to "
            f"{len(pending)} so the ratchet keeps tightening"
        )

    def test_every_deferred_cap_is_actually_uncapped(self) -> None:
        # A row claiming a DEFERRED cap while the code already caps it would
        # inflate the ceiling and make the ratchet unfalsifiable.
        sites = _call_sites()
        wrong = {
            key: sites.get(key)
            for key, (_cap, why) in _CAP_REGISTER.items()
            if why == _CONTROL_FIELDS_CAP_PENDING and sites.get(key) != "None"
        }
        assert not wrong, f"rows deferring a cap that the code already applies: {wrong}"
