"""``GET``/``PUT /api/dashboard/config``: the dashboard settings document."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import TYPE_CHECKING, Callable

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.files import (
        _MAX_BODY_BYTES,
        ALL_CHATS_CHOICES,
        LINK_PATTERN_PATTERN_MAX_LEN,
        LINK_PATTERN_URL_MAX_LEN,
        LINK_PATTERNS_MAX,
        MODEL_PICKER_HIDDEN_MODEL_ID_RE,
        MODEL_PICKER_HIDDEN_MODELS_MAX,
        PREFERRED_LANGUAGES,
        SESSION_FAVORITES_MAX,
        SESSION_FAVORITES_MAX_JSON_BYTES,
        SESSION_FOLDER_ROOT_MAX_CHARS,
        VALID_MEMORY_MODES,
        _body_err_code,
        _sel,
        all_chats_choice,
        all_chats_stored,
        audit_teammate_default,
        body_int,
        bytes_to_mb_figure,
        dashboard_replacing_non_object,
        default_session_folder_choosable,
        drained_to_thread,
        fsync_dir,
        knowledge_ceiling_bytes,
        link_pattern_url_ok,
        logger,
        memory_cloud_sync_policy_forbids,
        read_bounded_json,
        relayed_by_pane,
        ring_for_refused_save,
        session_favorite_from_raw,
        session_favorite_key,
        session_favorites_unchanged,
        teammate_access_ended,
        teammate_admission,
        validate_session_folder_root,
    )


async def api_dashboard_config(request: web.Request) -> web.Response:
    """GET/PUT /api/dashboard/config — read or write dashboard settings."""
    from kiro_crew.config.loader import KiroCrewConfig, overlay_pins  # noqa: F811

    # Owner gate for PUT: reject non-owner writes before paying the config-load
    # I/O cost. The check is cheap (in-memory predicate + optional off-thread
    # SEL audit on denial) compared to the KiroCrewConfig.load() thread hop
    # below, so non-owner PUT requests are rejected immediately.
    if request.method == "PUT":
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "dashboard_config.write")
        if owner_denied is not None:
            return owner_denied

    # Offloaded: KiroCrewConfig.load() stats, reads, parses, and validates config
    # files. The client polls this endpoint on an interval to pick up externally
    # edited dashboard.gitlab_hosts, so a slow or network-backed config directory
    # would otherwise stall the sole event loop on every poll.
    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    except asyncio.CancelledError:
        # A cancellation at this await (client disconnect mid-poll, gateway
        # shutdown) would otherwise unwind the handler before either the
        # read-success or the write-success/failure audit below, leaving an
        # authorized config access attempt entirely absent from the
        # tamper-evident SEL chain. Pair the landed request with an explicit
        # failure event, then re-raise so cancellation still propagates.
        _sel().log_tool_invocation(
            session_key="dashboard",
            tool_name=(
                "dashboard_config_write" if request.method == "PUT" else "dashboard_config_read"
            ),
            outcome="failure",
            error="request_cancelled",
        )
        raise
    if request.method == "PUT":
        # The toggles and numbers fit the shared cap; a favorites save adds two
        # lists (the new one and the `session_favorites_base` it was built on),
        # each up to the largest the validator accepts.
        body, body_err = await read_bounded_json(
            request, max_bytes=_MAX_BODY_BYTES + 2 * SESSION_FAVORITES_MAX_JSON_BYTES
        )
        if body_err is not None:
            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="failure",
                error=_body_err_code(body_err),
            )
            return body_err
        assert body is not None  # read_bounded_json returns (dict, None) on success
        _allowed = {
            "restore_sessions",
            "restore_window_minutes",
            "merge_queued_messages",
            "default_memory_mode",
            "default_approval_mode",
            "new_chat_crew_mode",
            "new_chat_previous_project",
            "widget_density",
            "verbosity",
            "preferred_language",
            "quick_send",
            "session_grid",
            "tail_fork_enabled",
            "fork_inherits_pin",
            "link_previews",
            "link_patterns",
            "session_favorites",
            "session_favorites_base",
            "mcp_app_panel",
            "auto_open_git_panel",
            "side_panel_always_open",
            "side_panel_pin_summary",
            "show_bot_sessions_in_list",
            "auto_open_conductor_board",
            "folder_suggestions_enabled",
            "folder_suggestions_auto_apply",
            "project_tags_enabled",
            "topic_tags_enabled",
            "session_card_source_links",
            "session_folder_root",
            "default_session_folder",
            "model_picker_hidden_models_add",
            "model_picker_hidden_models_remove",
        }
        # One-release backward-compat shim for removed key; delete after all clients update.
        deprecated_ignored_keys = {"tail_fork_head_handling"}
        # Read-only keys the GET exposes: both settings surfaces save with
        # `mutate({ ...dashCfg, ...patch })`, so every GET field comes back in the
        # PUT body. Drop them here instead of listing them in _allowed -- they
        # stay unwritable, but a round-tripped read-only field must not 400 an
        # unrelated toggle save.
        read_only_ignored_keys = {
            "default_approval_mode_pinned",
            "gitlab_hosts",
            "jira_hosts",
            "github_hosts",
            "bitbucket_server_hosts",
            "gerrit_hosts",
            "social_share_enabled",
            "social_share_sites",
            "decisions_enabled",
            "browse_enabled",
            "memory_cloud_sync_permitted",
            "model_picker_hidden_models",
            "model_picker_configured",
            "upload_max_mb",
            "knowledge_upload_max_mb",
            "knowledge_upload_max_bytes",
            "fork_worktree",
        }
        body = {
            k: v
            for k, v in body.items()
            if k not in deprecated_ignored_keys and k not in read_only_ignored_keys
        }
        unknown = set(body.keys()) - _allowed
        if unknown:
            _sel().log_tool_invocation(
                session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
            )
            return web.json_response({"error": f"Unknown fields: {unknown}"}, status=400)
        updates: dict[str, object] = {}
        # An admitted Shared Crew teammate's recheck when they save the new-chat default.
        default_writer: "Callable[[], bool] | None" = None
        hidden_model_add: list[str] | None = None
        hidden_model_remove: list[str] | None = None

        def _validated_hidden_model_list(
            field: str,
        ) -> tuple[list[str] | None, web.Response | None]:
            # mypy checks this owner before the handlers module, defers the
            # function, and loses the outer narrowing of ``body`` here.
            val = body[field]  # type: ignore[index]
            if not isinstance(val, list) or len(val) > MODEL_PICKER_HIDDEN_MODELS_MAX:
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return None, web.json_response(
                    {
                        "error": (
                            f"{field} must be an array of at most "
                            f"{MODEL_PICKER_HIDDEN_MODELS_MAX} model IDs"
                        ),
                        "code": "invalid_model_picker_hidden_models",
                    },
                    status=400,
                )
            hidden_models: list[str] = []
            seen_models: set[str] = set()
            for raw_model in val:
                if not isinstance(raw_model, str):
                    _sel().log_tool_invocation(
                        session_key="dashboard",
                        tool_name="dashboard_config_write",
                        outcome="failure",
                    )
                    return None, web.json_response(
                        {
                            "error": f"{field} entries must be strings",
                            "code": "invalid_model_picker_hidden_models",
                        },
                        status=400,
                    )
                model = raw_model.strip()
                if not model or model == "auto":
                    continue
                if not MODEL_PICKER_HIDDEN_MODEL_ID_RE.fullmatch(model):
                    _sel().log_tool_invocation(
                        session_key="dashboard",
                        tool_name="dashboard_config_write",
                        outcome="failure",
                    )
                    return None, web.json_response(
                        {
                            "error": f"{field} contains an invalid model ID",
                            "code": "invalid_model_picker_hidden_models",
                        },
                        status=400,
                    )
                if model not in seen_models:
                    seen_models.add(model)
                    hidden_models.append(model)
            return hidden_models, None

        if "restore_sessions" in body:
            val = body["restore_sessions"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {"error": "restore_sessions must be a boolean"}, status=400
                )
            updates["restore_sessions"] = val
        try:
            if "restore_window_minutes" in body:
                updates["restore_window_minutes"] = max(
                    0, min(1440, body_int(body["restore_window_minutes"]))
                )
        except (TypeError, ValueError):
            _sel().log_tool_invocation(
                session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
            )
            return web.json_response(
                {"error": "restore_window_minutes must be an integer"}, status=400
            )
        if "merge_queued_messages" in body:
            val = body["merge_queued_messages"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {"error": "merge_queued_messages must be a boolean"}, status=400
                )
            updates["merge_queued_messages"] = val
        if "default_memory_mode" in body:
            val = body["default_memory_mode"]
            if val not in VALID_MEMORY_MODES:
                _sel().log_tool_invocation(
                    session_key="dashboard",
                    tool_name="dashboard_config_write",
                    outcome="failure",
                )
                return web.json_response(
                    {
                        "error": "default_memory_mode must be 'persistent', "
                        "'incognito' or 'temporary'",
                        "code": "invalid_default_memory_mode",
                    },
                    status=400,
                )
            updates["default_memory_mode"] = val
        if "default_approval_mode" in body:
            from kiro_crew.dashboard.handlers.source_providers import (
                is_host_owner_dashboard_request,
            )

            # The start mode of new chats, Trust included: the machine owner's, and an
            # admitted Shared Crew teammate's (the owner-only table has no row for it),
            # rechecked under the config lock and audited under their own name. A
            # relayed pane (which the relay already refuses this route) gives no
            # standing grant.
            default_writer = (
                None if is_host_owner_dashboard_request(request) else teammate_admission(request)
            )
            if not (
                is_host_owner_dashboard_request(request) or default_writer is not None
            ) or relayed_by_pane(request):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "Only the machine owner can set the approval mode for new chats",
                        "code": "default_approval_mode_owner_only",
                    },
                    status=403,
                )
            val = body["default_approval_mode"]
            if not isinstance(val, str) or val not in ALL_CHATS_CHOICES:
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "default_approval_mode must be 'off', 'normal', "
                        "'trust_reads', 'approve_for_me' or 'trust'",
                        "code": "invalid_default_approval_mode",
                    },
                    status=400,
                )
            updates["default_approval_mode"] = all_chats_stored(val)
        if "new_chat_crew_mode" in body:
            val = body["new_chat_crew_mode"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "new_chat_crew_mode must be a boolean",
                        "code": "invalid_new_chat_crew_mode",
                    },
                    status=400,
                )
            updates["new_chat_crew_mode"] = val
        if "new_chat_previous_project" in body:
            val = body["new_chat_previous_project"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "new_chat_previous_project must be a boolean",
                        "code": "invalid_new_chat_previous_project",
                    },
                    status=400,
                )
            updates["new_chat_previous_project"] = val
        if "widget_density" in body:
            val = body["widget_density"]
            if val not in ("more", "less"):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {"error": "widget_density must be 'more' or 'less'"}, status=400
                )
            updates["widget_density"] = val
        if "link_patterns" in body:
            val = body["link_patterns"]
            cleaned: list[dict[str, str]] = []
            # Reject (not silently drop) malformed entries: this path serves the
            # settings editor, and a dropped rule with a 200 would read as saved.
            # Regex VALIDITY is not checked -- patterns are compiled by the
            # browser in the JavaScript dialect, which Python cannot arbitrate.
            ok = isinstance(val, list) and len(val) <= LINK_PATTERNS_MAX
            if ok:
                seen_patterns: set[str] = set()
                for entry in val:
                    pattern = entry.get("pattern") if isinstance(entry, dict) else None
                    url = entry.get("url") if isinstance(entry, dict) else None
                    if not isinstance(pattern, str) or not isinstance(url, str):
                        ok = False
                        break
                    # Pattern text is stored EXACTLY as authored -- whitespace
                    # in a regex is load-bearing, so strip() only decides
                    # blankness (mirrors the load coercer). URL edge-trim is
                    # safe: the template is expanded, never matched.
                    url = url.strip()
                    if not pattern.strip() or len(pattern) > LINK_PATTERN_PATTERN_MAX_LEN:
                        ok = False
                        break
                    # http(s) only: these templates become anchors in every
                    # transcript, so javascript:/file: must not reach disk. The
                    # shared validator also applies the renderer's
                    # origin-stability rule, so a rule that saves is a rule
                    # that linkifies.
                    if len(url) > LINK_PATTERN_URL_MAX_LEN or not link_pattern_url_ok(url):
                        ok = False
                        break
                    # Duplicate patterns must be rejected here, not deduped:
                    # the load-time coercer keeps only the first of a pair, so
                    # accepting both would persist rules that GET then omits —
                    # and the editor's next whole-list save would silently
                    # delete the survivor's twin from disk.
                    if pattern in seen_patterns:
                        ok = False
                        break
                    seen_patterns.add(pattern)
                    cleaned.append({"pattern": pattern, "url": url})
            if not ok:
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": (
                            f"link_patterns must be a list of at most {LINK_PATTERNS_MAX}"
                            " {pattern, url} objects with distinct non-empty patterns and"
                            " an absolute http(s) url template containing {match}"
                        ),
                        "code": "invalid_link_patterns",
                    },
                    status=400,
                )
            updates["link_patterns"] = cleaned
        if "session_favorites" in body:
            val = body["session_favorites"]
            # Refused, not dropped: this path serves the settings editor, and a
            # favorite dropped with a 200 would read as saved. The loader's
            # validator, so a save that succeeds is one the next load keeps.
            failed = "" if isinstance(val, list) and len(val) <= SESSION_FAVORITES_MAX else "list"
            favorites: list[dict[str, str]] = []
            # A favorite is kept once: the editor finds a row again by value, so a
            # second identical row would let a change meant for one land on the other.
            seen: set[tuple[str, ...]] = set()
            if not failed:
                for position, entry in enumerate(val):
                    favorite, field_name = session_favorite_from_raw(entry)
                    if favorite is not None and session_favorite_key(favorite) in seen:
                        favorite, field_name = None, "duplicate"
                    if favorite is None:
                        failed = f"{position}.{field_name}"
                        break
                    seen.add(session_favorite_key(favorite))
                    favorites.append(asdict(favorite))
            if failed:
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": (
                            f"session_favorites must be a list of at most {SESSION_FAVORITES_MAX}"
                            f" favorites; invalid: {failed}"
                        ),
                        "code": "invalid_session_favorites",
                        "field": failed,
                    },
                    status=400,
                )
            updates["session_favorites"] = favorites
        # The list a favorites write was built on. The write replaces the whole
        # list, so it lands only while that list is still the stored one, checked
        # under the config locks below; otherwise 409 and the editor rebuilds its
        # change on the list as saved now.
        favorites_base: object = body.get("session_favorites_base")
        if "session_favorites_base" in body and (
            "session_favorites" not in body or not isinstance(favorites_base, list)
        ):
            _sel().log_tool_invocation(
                session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
            )
            return web.json_response(
                {
                    "error": "session_favorites_base must be a list sent with session_favorites",
                    "code": "invalid_session_favorites",
                    "field": "base",
                },
                status=400,
            )
        if "verbosity" in body:
            # An older client may still send the retired ``ultra``; store
            # what it now means instead of rejecting the write. Spelled out
            # here (mirrors config.sections.LEGACY_VERBOSITY_ALIASES) because a
            # file_api owner may not import project modules at runtime.
            val = body["verbosity"]
            if val == "ultra":
                val = "answer_only"
            if val not in ("default", "concise", "answer_only"):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {"error": "verbosity must be 'default', 'concise' or 'answer_only'"},
                    status=400,
                )
            updates["verbosity"] = val
        if "preferred_language" in body:
            val = body["preferred_language"]
            if val != "" and (not isinstance(val, str) or val not in PREFERRED_LANGUAGES):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "preferred_language must be '' (auto) or one of "
                        + ", ".join(PREFERRED_LANGUAGES),
                        "code": "invalid_preferred_language",
                    },
                    status=400,
                )
            updates["preferred_language"] = val
        if "tail_fork_enabled" in body:
            val = body["tail_fork_enabled"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {"error": "tail_fork_enabled must be a boolean"}, status=400
                )
            updates["tail_fork_enabled"] = val
        if "fork_inherits_pin" in body:
            val = body["fork_inherits_pin"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "fork_inherits_pin must be a boolean",
                        "code": "invalid_fork_inherits_pin",
                    },
                    status=400,
                )
            updates["fork_inherits_pin"] = val
        if "folder_suggestions_enabled" in body:
            val = body["folder_suggestions_enabled"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "folder_suggestions_enabled must be a boolean",
                        "code": "invalid_folder_suggestions_enabled",
                    },
                    status=400,
                )
            updates["folder_suggestions_enabled"] = val
        if "folder_suggestions_auto_apply" in body:
            val = body["folder_suggestions_auto_apply"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "folder_suggestions_auto_apply must be a boolean",
                        "code": "invalid_folder_suggestions_auto_apply",
                    },
                    status=400,
                )
            updates["folder_suggestions_auto_apply"] = val
        for tags_key in ("project_tags_enabled", "topic_tags_enabled"):
            if tags_key not in body:
                continue
            val = body[tags_key]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": f"{tags_key} must be a boolean",
                        "code": f"invalid_{tags_key}",
                    },
                    status=400,
                )
            updates[tags_key] = val
        if "link_previews" in body:
            val = body["link_previews"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "link_previews must be a boolean",
                        "code": "invalid_link_previews",
                    },
                    status=400,
                )
            updates["link_previews"] = val
        if "quick_send" in body:
            val = body["quick_send"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response({"error": "quick_send must be a boolean"}, status=400)
            updates["quick_send"] = val
        if "session_grid" in body:
            val = body["session_grid"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response({"error": "session_grid must be a boolean"}, status=400)
            updates["session_grid"] = val
        if "mcp_app_panel" in body:
            val = body["mcp_app_panel"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "mcp_app_panel must be a boolean",
                        "code": "invalid_mcp_app_panel",
                    },
                    status=400,
                )
            updates["mcp_app_panel"] = val
        if "auto_open_git_panel" in body:
            val = body["auto_open_git_panel"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "auto_open_git_panel must be a boolean",
                        "code": "invalid_auto_open_git_panel",
                    },
                    status=400,
                )
            updates["auto_open_git_panel"] = val
        if "side_panel_always_open" in body:
            val = body["side_panel_always_open"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "side_panel_always_open must be a boolean",
                        "code": "invalid_side_panel_always_open",
                    },
                    status=400,
                )
            updates["side_panel_always_open"] = val
        if "side_panel_pin_summary" in body:
            val = body["side_panel_pin_summary"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "side_panel_pin_summary must be a boolean",
                        "code": "invalid_side_panel_pin_summary",
                    },
                    status=400,
                )
            updates["side_panel_pin_summary"] = val
        if "show_bot_sessions_in_list" in body:
            val = body["show_bot_sessions_in_list"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "show_bot_sessions_in_list must be a boolean",
                        "code": "invalid_show_bot_sessions_in_list",
                    },
                    status=400,
                )
            updates["show_bot_sessions_in_list"] = val
        if "auto_open_conductor_board" in body:
            val = body["auto_open_conductor_board"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "auto_open_conductor_board must be a boolean",
                        "code": "invalid_auto_open_conductor_board",
                    },
                    status=400,
                )
            updates["auto_open_conductor_board"] = val
        if "session_card_source_links" in body:
            val = body["session_card_source_links"]
            if not isinstance(val, bool):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "session_card_source_links must be a boolean",
                        "code": "invalid_session_card_source_links",
                    },
                    status=400,
                )
            updates["session_card_source_links"] = val
        if "session_folder_root" in body:
            val = body["session_folder_root"]
            if not isinstance(val, str) or len(val) > SESSION_FOLDER_ROOT_MAX_CHARS:
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": (
                            "session_folder_root must be a path of at most "
                            f"{SESSION_FOLDER_ROOT_MAX_CHARS} characters"
                        ),
                        "code": "invalid_session_folder_root",
                    },
                    status=400,
                )
            # Every save sends the whole settings document back, so an unchanged
            # value is a round trip, not a choice: it is neither re-validated nor
            # rewritten, and a root that has since gone missing cannot block an
            # unrelated toggle. Creation re-validates it on every use anyway.
            if val.strip() != cfg.dashboard.session_folder_root:
                resolved, root_err = await asyncio.to_thread(validate_session_folder_root, val)
                if root_err:
                    _sel().log_tool_invocation(
                        session_key="dashboard",
                        tool_name="dashboard_config_write",
                        outcome="failure",
                        error="invalid_session_folder_root",
                    )
                    return web.json_response(
                        {"error": root_err, "code": "invalid_session_folder_root"},
                        status=400,
                    )
                updates["session_folder_root"] = resolved
        if "default_session_folder" in body:
            val = body["default_session_folder"]
            if not isinstance(val, str):
                _sel().log_tool_invocation(
                    session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
                )
                return web.json_response(
                    {
                        "error": "default_session_folder must be a folder ID or empty",
                        "code": "invalid_default_session_folder",
                    },
                    status=400,
                )
            val = val.strip()
            # Same round-trip rule as session_folder_root: an unchanged value is
            # not a choice, so a folder deleted since it was chosen cannot make an
            # unrelated toggle save fail. Creation ignores a missing folder anyway.
            if val != cfg.dashboard.default_session_folder:
                if val and not await default_session_folder_choosable(request.app["state"], val):
                    _sel().log_tool_invocation(
                        session_key="dashboard",
                        tool_name="dashboard_config_write",
                        outcome="failure",
                        error="invalid_default_session_folder",
                    )
                    return web.json_response(
                        {
                            "error": "default_session_folder must name one of your folders",
                            "code": "invalid_default_session_folder",
                        },
                        status=400,
                    )
                updates["default_session_folder"] = val
        if "model_picker_hidden_models_add" in body:
            hidden_model_add, error_response = _validated_hidden_model_list(
                "model_picker_hidden_models_add"
            )
            if error_response is not None:
                return error_response
            updates["model_picker_configured"] = True
        if "model_picker_hidden_models_remove" in body:
            hidden_model_remove, error_response = _validated_hidden_model_list(
                "model_picker_hidden_models_remove"
            )
            if error_response is not None:
                return error_response
            updates["model_picker_configured"] = True
        # 409, nothing written, when config.local.json sets a key this save writes:
        # it merges over config.json, so the value would not take effect (the
        # Settings save's answer, ``core_config_patch``).
        written = [*updates]
        if hidden_model_add is not None or hidden_model_remove is not None:
            written.append("model_picker_hidden_models")
        owned = await asyncio.to_thread(
            lambda: next((key for key in written if overlay_pins("dashboard", key)), None)
        )
        if owned is not None:
            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="failure",
                error="config_overlay_owned",
            )
            return web.json_response(
                {
                    "error": f"dashboard.{owned} is set in config.local.json, which "
                    "overrides this setting. Change or remove it there.",
                    "code": "config_overlay_owned",
                    "overlay_override": True,
                },
                status=409,
            )
        # What the drop of an old-YOLO move changed: put back if the default never lands.
        # The All chats lock is held from the drop to that decision (released below).
        move_undo: list = []
        move_lock = None
        if "default_approval_mode" in updates:
            # Newer than an old-YOLO move still waiting for the chats: dropped under
            # the All chats lock the move runs under, so the move either finished
            # before this save or never runs. A drop the disk refused writes nothing.
            from kiro_crew.dashboard import mode_scope, yolo_migration

            move_lock = mode_scope._all_chats_lock(request.app["state"])
            try:
                await move_lock.acquire()
            except asyncio.CancelledError:
                # Cancelled while it queued behind a press: nothing was changed.
                _sel().log_tool_invocation(
                    session_key="dashboard",
                    tool_name="dashboard_config_write",
                    outcome="failure",
                    error="request_cancelled",
                )
                raise
            try:
                move_dropped = await drained_to_thread(yolo_migration.cancel, move_undo)
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError):
                    _sel().log_tool_invocation(
                        session_key="dashboard",
                        tool_name="dashboard_config_write",
                        outcome="failure",
                        error="request_cancelled",
                    )
                try:
                    await mode_scope._restore_move(request.app["state"], move_undo)
                finally:
                    move_lock.release()
                raise
            if not move_dropped:
                try:
                    await mode_scope._restore_move(request.app["state"], move_undo)
                finally:
                    move_lock.release()
                _sel().log_tool_invocation(
                    session_key="dashboard",
                    tool_name="dashboard_config_write",
                    outcome="failure",
                    error="mode_not_saved",
                )
                return mode_scope.not_saved_response()
        # Serialize the read-modify-write under BOTH config locks so no concurrent
        # writer -- in-process OR another process -- can clobber it:
        #  * update_config_locked holds the cross-process advisory file lock
        #    (<config>.lock) for the whole read-modify-write, so a concurrent
        #    `kirocrew config set` (which takes that same file lock) cannot land
        #    between our read and write and be silently discarded.
        #  * wrapping it in _get_config_lock() (the repo-wide, loop-bound asyncio
        #    lock) serializes it against the legacy in-process writers that still
        #    save under that asyncio lock alone.
        # Both run OFF-THREAD so the event loop is never blocked. Only the
        # dashboard.<field> keys this request validated are written, leaving every
        # other config section on disk untouched. GET stays lock-free.
        from kiro_crew.config.loader import (  # noqa: F811
            ConfigReadError,
            PendingEditBlocksSave,
            _lock_target,
            config_path,
            update_config_locked,
        )
        from kiro_crew.dashboard.handlers.agents import (  # lazy: import cycle
            _get_config_lock,
        )

        ended_at_write = False
        committed = False
        favorites_changed: list[bool] = []

        def _apply_dashboard_updates(data: dict) -> dict | None:
            nonlocal ended_at_write
            if default_writer is not None and not default_writer():
                # Under both config locks: a teammate whose access ended writes nothing.
                ended_at_write = True
                return None
            # `dashboard` is normally a dict; tolerate a missing or malformed
            # (non-dict, e.g. a hand-edited/corrupt `[]`) section by replacing it
            # with a fresh dict rather than raising TypeError mid-write. The prior
            # non-dict value carried no valid dashboard settings, so this recovers
            # the section instead of losing data, and leaves other config keys
            # untouched. It did read as every default-on preview off, and still does.
            section = data.get("dashboard")
            if not isinstance(section, dict):
                fresh: dict = {}
                if "dashboard" in data:
                    fresh = dashboard_replacing_non_object(fresh)
                section = data["dashboard"] = fresh
            if favorites_base is not None and not session_favorites_unchanged(
                section.get("session_favorites"), favorites_base
            ):
                # None writes nothing, so the other save's favorite survives.
                favorites_changed.append(True)
                return None
            if hidden_model_add is not None or hidden_model_remove is not None:
                current = section.get("model_picker_hidden_models")
                current_models = current if isinstance(current, list) else []
                remove = set(hidden_model_remove or [])
                merged_models: list[str] = []
                seen_models: set[str] = set()
                for raw_model in current_models:
                    if not isinstance(raw_model, str):
                        continue
                    model = raw_model.strip()
                    if not model or model == "auto" or model in remove or model in seen_models:
                        continue
                    seen_models.add(model)
                    merged_models.append(model)
                for model in hidden_model_add or []:
                    if model not in seen_models:
                        seen_models.add(model)
                        merged_models.append(model)
                section["model_picker_hidden_models"] = merged_models
            for _field, _value in updates.items():
                section[_field] = _value
            return data

        # False once a refused directory sync leaves the replaced file's survival
        # across a power loss unconfirmed.
        synced = True
        durable = "default_approval_mode" in updates

        def _write_and_audit() -> None:
            nonlocal committed, synced
            update_config_locked(mutate=_apply_dashboard_updates, fsync=durable)
            committed = not ended_at_write and not favorites_changed
            if committed and durable and default_writer is not None:
                # In the worker, with the write: the record of a teammate's committed
                # change does not depend on the HTTP wait.
                audit_teammate_default(request, str(updates["default_approval_mode"]))
            if committed and durable:
                try:
                    fsync_dir(_lock_target(config_path()).parent)
                except OSError:
                    # The file is already replaced and the config cache invalidated,
                    # so the new default is in effect: answered as saved but
                    # unconfirmed, as the All chats press answers.
                    logger.warning("Could not sync the new-chat default's directory", exc_info=True)
                    synced = False

        try:
            async with _get_config_lock():
                # Waited out on a cancel, so what landed is known below.
                await drained_to_thread(_write_and_audit)
                if ended_at_write:
                    return teammate_access_ended()
        except asyncio.CancelledError:
            # Cancellation (client disconnect / gateway shutdown) during the
            # off-thread write does NOT hit the `except Exception` below
            # (CancelledError is a BaseException), and the worker may still land
            # the write -- so the authorized attempt would vanish from the SEL
            # chain. Log a failure outcome, then re-raise so cancellation still
            # propagates. Mirrors the load guard above; both satisfy the
            # backend-security-controls audit contract. The worker was waited out, so
            # a file it replaced is logged as a change in force.
            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="success" if committed else "failure",
                error=(
                    "request_cancelled_sync_unconfirmed"
                    if committed and not synced
                    else "request_cancelled"
                ),
            )
            raise
        except PendingEditBlocksSave:
            # config.json has a change pending owner review: logged like any refused
            # write, then the dashboard chain answers 409 with the code the UI links
            # to the pending card.
            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="failure",
                error="file_pending_review",
            )
            raise
        except ConfigReadError:
            # config.json does not parse: update_config_locked's fail-closed read
            # refused it and left the bytes alone. Its own code lets the page say
            # so and point at the bell note that names the line, instead of the
            # generic failure below.
            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="failure",
                error="config_unreadable",
            )
            logger.warning("dashboard config write refused: config.json is unreadable")
            await ring_for_refused_save(request.app.get("state"))
            return web.json_response(
                {"error": "failed to read config file", "code": "config_unreadable"},
                status=500,
            )
        except Exception:
            # Any other failure to land the write must still leave a tamper-evident
            # SEL entry rather than escaping as an unlogged 500.
            _sel().log_tool_invocation(
                session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
            )
            logger.exception("dashboard config write failed")
            return web.json_response(
                {
                    "error": "failed to save dashboard config",
                    "code": "dashboard_config_write_failed",
                },
                status=500,
            )
        finally:
            if move_lock is not None:
                try:
                    if not committed:
                        from kiro_crew.dashboard import mode_scope

                        await mode_scope._restore_move(request.app["state"], move_undo)
                finally:
                    # Released even when a cancel lands in the restore.
                    move_lock.release()
        if favorites_changed:
            # Another save changed the favorites after this one read them.
            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="failure",
                error="session_favorites_changed",
            )
            return web.json_response(
                {
                    "error": "the saved favorites changed since they were read",
                    "code": "session_favorites_changed",
                },
                status=409,
            )
        if synced:
            _sel().log_tool_invocation(
                session_key="dashboard", tool_name="dashboard_config_write", outcome="success"
            )
        else:
            from kiro_crew.dashboard import mode_scope

            _sel().log_tool_invocation(
                session_key="dashboard",
                tool_name="dashboard_config_write",
                outcome="success",
                error="dir_sync_refused",
            )
            state = request.app.get("state")
            if state is not None:
                mode_scope.notify_may_not_be_saved(state)
        chips_written = updates.get("session_card_source_links")
        if isinstance(chips_written, bool):
            # Publish the new value NOW instead of leaving it to the next
            # allowlist refresh. That refresh is on a 30s TTL, so without this
            # the sidebar keeps rendering chips for up to half a minute after an
            # explicit click -- the switch acknowledges itself instantly and
            # nothing appears to happen, which reads as broken. This handler
            # already knows the value, so polling for it is the wrong shape.
            #
            # The push is the other half: the publisher bumps the shared
            # generation, but the owner websocket only compares that generation
            # once per TTL round, so a push here is what re-serializes the slots
            # with the new answer.
            #
            # The value is read OUTSIDE the try on purpose: only the publish and
            # the push may fail silently, so a body that never carried this key
            # cannot reach the publisher at all -- and a test can tell the two
            # apart instead of a swallowed KeyError standing in for the guard.
            try:
                from kiro_crew.dashboard.handlers.source_providers import (  # lazy: import cycle
                    publish_session_card_chips_now,
                )

                await publish_session_card_chips_now(chips_written)
                state = request.app.get("state")
                if state is not None:
                    state.push_slots_update()
            except Exception:
                # Best-effort: the write itself succeeded, and the next refresh
                # round picks the value up within one TTL. Failing the request
                # here would report a saved setting as unsaved.
                logger.debug("chip-switch snapshot publish failed", exc_info=True)
        return web.json_response({"ok": True} if synced else {"ok": True, "saved": False})
    _sel().log_tool_invocation(
        session_key="dashboard", tool_name="dashboard_config_read", outcome="success"
    )
    # Governance-derived, not a config value: the dashboard draws the "Share as
    # image" entry only when this is true, and it has no other way to know — the
    # share card has no server-side action to refuse, so this read IS the
    # enforcement point. Resolved off-thread (profile resolution may read from
    # disk); every decision is SEL-audited by the probe itself.
    from kiro_crew.dashboard import social_share
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
    from kiro_crew.decisions.capability import denied_sides

    social_share_denied = await asyncio.to_thread(social_share.is_share_denied)
    # Which share sites the dialog may offer (the policy's ``sites`` list). Not
    # read when the entry itself is withdrawn: no site could be offered then.
    share_sites = (
        [] if social_share_denied else await asyncio.to_thread(social_share.permitted_sites)
    )
    # Same shape, same reason: the Decisions feature-preview card draws its controls
    # only when the ceiling permits the seam, and the administrator's notice when it
    # does not, and this endpoint is the only place the dashboard can learn that. Presentation, not the control -- the consent PUT and the gate's
    # own consent read are the two chokepoints (``decisions/capability.py``). The card
    # is drawn while EITHER side permits: a fleet that allows hosted Jev but withdraws
    # local models (``capabilities.decisions_local``) still needs the card. A pinned
    # ``capabilities.decisions`` deny covers the local side too, so it draws the notice.
    # Both rows evaluated in one hop, each audited once, never short-circuited.
    hosted_denied, local_denied = await asyncio.to_thread(denied_sides)
    decisions_denied = hosted_denied and local_denied
    # Same again for the browser: Settings -> Browser and the live card show the
    # policy line instead of their controls. Presentation only; every browser route
    # and the engine refuse on their own (``browser_harness/governance.py``).
    from kiro_crew.browser_harness.governance import browse_denied_async

    browse_denied = await browse_denied_async(audit=False)
    # And for account memory sync: Settings -> Memory disables its switch and says why
    # instead of letting an enabling write be refused. Presentation only, so a refusal
    # is not audited here; the PATCH, the sync round and the first-run load each ask
    # ``memory_cloud_sync.control`` again and refuse on their own.
    memory_cloud_sync_denied = await asyncio.to_thread(memory_cloud_sync_policy_forbids)
    approval_mode_pinned = await asyncio.to_thread(
        overlay_pins, "dashboard", "default_approval_mode"
    )
    knowledge_ceiling = knowledge_ceiling_bytes(
        cfg.dashboard.upload_max_mb, float(cfg.knowledge.max_ingest_file_mb)
    )
    # Saved favorites can name projects and templates from other chats. A pane
    # presents its owner's session, so check the relay marker as well as the caller.
    can_read_favorites = (
        "state" in request.app
        and request.app["state"] is not None
        and not relayed_by_pane(request)
        and is_owner_dashboard_request(request)
    )
    return web.json_response(
        {
            "restore_sessions": cfg.dashboard.restore_sessions,
            "restore_window_minutes": cfg.dashboard.restore_window_minutes,
            "merge_queued_messages": cfg.dashboard.merge_queued_messages,
            "default_memory_mode": cfg.dashboard.default_memory_mode,
            "default_approval_mode": all_chats_choice(cfg.dashboard.default_approval_mode),
            # Read-only: config.local.json sets the mode, so a save here and an All chats
            # press are both refused 409.
            "default_approval_mode_pinned": approval_mode_pinned,
            "new_chat_crew_mode": cfg.dashboard.new_chat_crew_mode,
            "new_chat_previous_project": cfg.dashboard.new_chat_previous_project,
            "widget_density": cfg.dashboard.widget_density,
            "verbosity": cfg.dashboard.verbosity,
            "preferred_language": cfg.dashboard.preferred_language,
            "quick_send": cfg.dashboard.quick_send,
            "session_grid": cfg.dashboard.session_grid,
            "mcp_app_panel": cfg.dashboard.mcp_app_panel,
            "auto_open_git_panel": cfg.dashboard.auto_open_git_panel,
            "side_panel_always_open": cfg.dashboard.side_panel_always_open,
            "side_panel_pin_summary": cfg.dashboard.side_panel_pin_summary,
            "show_bot_sessions_in_list": cfg.dashboard.show_bot_sessions_in_list,
            "auto_open_conductor_board": cfg.dashboard.auto_open_conductor_board,
            "session_card_source_links": cfg.dashboard.session_card_source_links,
            "session_folder_root": cfg.dashboard.session_folder_root,
            "default_session_folder": cfg.dashboard.default_session_folder,
            "tail_fork_enabled": cfg.dashboard.tail_fork_enabled,
            "fork_inherits_pin": cfg.dashboard.fork_inherits_pin,
            # Read-only (absent from the PUT allowlist): this gateway's fork route takes
            # `worktree: true`. An older route ignores that field and makes a plain fork
            # in the source's folder, so a dashboard that reads no key offers no such fork.
            "fork_worktree": True,
            "link_previews": cfg.dashboard.link_previews,
            "folder_suggestions_enabled": cfg.dashboard.folder_suggestions_enabled,
            "folder_suggestions_auto_apply": cfg.dashboard.folder_suggestions_auto_apply,
            "project_tags_enabled": cfg.dashboard.project_tags_enabled,
            "topic_tags_enabled": cfg.dashboard.topic_tags_enabled,
            "model_picker_hidden_models": list(cfg.dashboard.model_picker_hidden_models),
            "model_picker_configured": cfg.dashboard.model_picker_configured,
            # Read-only here (absent from the PUT allowlist above): authorizing a
            # self-managed GitLab instance is a config-file decision, not a
            # dashboard toggle. The client uses it only to decide which pasted
            # links become source tabs; the provider handler re-checks every URL.
            "gitlab_hosts": list(cfg.dashboard.gitlab_hosts),
            # Same discipline for Jira: Atlassian Cloud (*.atlassian.net) is
            # auto-recognized; self-hosted instances need explicit allowlisting.
            "jira_hosts": list(cfg.dashboard.jira_hosts),
            # And for GitHub Enterprise: github.com is always recognized, any
            # other GitHub host only when the operator listed it.
            "github_hosts": list(cfg.dashboard.github_hosts),
            # And for Bitbucket Server, which has no public default host at all.
            "bitbucket_server_hosts": list(cfg.dashboard.bitbucket_server_hosts),
            # And for Gerrit, likewise recognized only through its allowlist.
            "gerrit_hosts": list(cfg.dashboard.gerrit_hosts),
            # Read-only: the per-file upload ceiling (`dashboard.upload_max_mb`).
            # Both composers pre-check against it and name it in their refusal;
            # the upload handlers enforce it again server-side.
            "upload_max_mb": cfg.dashboard.upload_max_mb,
            # Read-only: the Knowledge upload ceiling, which ingestion's own
            # `knowledge.max_ingest_file_mb` also bounds. The Knowledge page
            # shows it, rounded to one decimal; the page pre-checks a file
            # against the exact byte figure, which is what the ingest handler
            # enforces.
            "knowledge_upload_max_mb": bytes_to_mb_figure(knowledge_ceiling),
            "knowledge_upload_max_bytes": knowledge_ceiling,
            # Read-only: the `capabilities.social_share` governance answer. False
            # withdraws the "Share as image" menu entry; there is no toggle behind
            # it, so nothing here is writable.
            "social_share_enabled": not social_share_denied,
            # Read-only: the share site ids (`x`, `linkedin`) the ceiling permits.
            # The dialog draws only these buttons and re-reads this list before it
            # opens a site.
            "social_share_sites": share_sites,
            # Read-only: the `capabilities.decisions` governance answer. False makes
            # the Decisions feature-preview card draw the administrator's notice in
            # place of its controls; the owner's own switch is the keystone behind
            # `/api/decisions/consent`, never a field here.
            "decisions_enabled": not decisions_denied,
            # Read-only: the `capabilities.browse` governance answer. False makes
            # Settings -> Browser and the live browser card say browsing is off by
            # policy, with no install or takeover control.
            "browse_enabled": not browse_denied,
            # Read-only: the `capabilities.memory_cloud_sync` governance answer. False
            # makes Settings -> Memory disable the account sync switch with the policy
            # line. Named apart from the owner's own `memory.cloud_sync_enabled`, which
            # the switch still shows.
            "memory_cloud_sync_permitted": not memory_cloud_sync_denied,
            # Read-write (unlike the host allowlists above): a rule only changes
            # how this dashboard RENDERS text -- it grants no fetch and no CLI
            # any authority -- so the settings editor may manage it.
            "link_patterns": [
                {"pattern": rule.pattern, "url": rule.url} for rule in cfg.dashboard.link_patterns
            ],
            "session_favorites": (
                [asdict(favorite) for favorite in cfg.dashboard.session_favorites]
                if can_read_favorites
                else []
            ),
        }
    )
