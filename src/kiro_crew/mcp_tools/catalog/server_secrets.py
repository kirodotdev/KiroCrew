"""Tool declaration of the ``server_secrets`` domain of ``kirocrew-core``.

The handler is in :mod:`kiro_crew.mcp_tools.server_secrets`. The secrets reach
chats on a connected server's runners, so the tool is listed under the same
switch as the runner tools; :func:`schemas` declares it always.
"""

from __future__ import annotations

from typing import Any


def schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": "server_secrets",
            "description": (
                "Manage the secrets the person keeps on their connected Kiro Crew Server "
                "server. Every chat they run on its runners starts with them in place: GitHub "
                "sign-in for gh and git, AWS profiles for the aws CLI and SDKs, environment "
                "variables, files in the home folder. list shows names and where each one "
                "appears, never a value. When a command needs a credential this chat does not "
                "have, list first. Save a value only when you already hold it (a token a "
                "command just made). Never ask the person to paste a secret into the chat: "
                "ask them to add it in Settings > Session Environments, on the server's card."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "save", "on", "off", "remove"],
                        "description": "save adds the secret, or changes the fields given of "
                        "the one with that name. on and off decide whether chats get it.",
                    },
                    "name": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "The secret's name. Needed for all but list.",
                    },
                    "kind": {"type": "string", "enum": ["github", "aws", "env", "file"]},
                    "fields": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "maxProperties": 8,
                        "description": "For save. github: token, host?, git_name?, git_email?. "
                        "aws: access_key_id, secret_access_key, session_token?, region?, "
                        "profile? (default). env: variable, value. file: path under the home "
                        "folder such as .kube/config, content.",
                    },
                    "server": {
                        "type": "string",
                        "maxLength": 300,
                        "description": "The connected server's name. Leave out when only one is "
                        "connected.",
                    },
                },
                "required": ["action"],
            },
        }
    ]


def advertised() -> list[dict[str, Any]]:
    """The tool while runner pools are on (Session Environments); none while readably off."""
    try:
        from kiro_crew.connected_servers.flag import runner_pools_enabled

        if not runner_pools_enabled():
            return []
    except Exception:  # noqa: BLE001 - an unreadable switch lists it; the gateway refuses
        pass
    return schemas()
