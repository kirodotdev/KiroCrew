"""Where a ``plugin.import`` card imports from: the asking chat's own folder, set by the gateway.

``propose_change`` hands the agent's parameters here before the card is built
(``handlers.change_cards.api_cards_agent_propose``). The gateway adds ``workspace``,
the working folder of the asking chat's live session, as ``request_server`` reads it
for a project server (``request_server_page.project_place``); a caller that names it
is refused, and a chat with no live session or no absolute folder raises no card. The
import route checks the plugin folder against that folder again when the card is
pressed (:func:`kiro_crew.apps.plugin_import_checks.contained_source`).
"""

from __future__ import annotations

import os
from typing import Any

from aiohttp import web

from kiro_crew import change_card_skill_kinds as skill_kinds
from kiro_crew.dashboard.change_cards import CardError


def plugin_import_params(request: web.Request, sk: str, params: Any) -> dict[str, Any]:
    """*params* with the chat's folder added, or raise ``CardError``."""
    if not isinstance(params, dict):
        raise CardError(400, "invalid_params", "params must be an object")
    named = sorted(set(params) & set(skill_kinds.GATEWAY_FIELDS))
    if named:
        raise CardError(400, "invalid_param", f"'{named[0]}' is set by the gateway, not the caller")
    state = request.app["state"]
    get_provider = getattr(getattr(state, "sessions", None), "get_provider", None)
    provider = get_provider(sk) if callable(get_provider) else None
    folder = str(getattr(provider, "cwd", "") or "")
    if provider is None or not os.path.isabs(folder):
        raise CardError(403, "no_chat_folder", "this chat has no folder to import a plugin from")
    return {**params, skill_kinds.PARAM_WORKSPACE: folder}


__all__ = ["plugin_import_params"]
