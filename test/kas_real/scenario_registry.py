"""Scenario a: registry mode keeps a session to the servers its catalog lists.

The signed-in identity is an organization's (``Enterprise``), whose profile turns
registry mode on and names a loopback catalog (:class:`registry_fake.RegistryFake`).
The catalog lists one user server, ``e2e-reg``, and Crew's own control-plane servers.
The user's ``mcp.json`` holds a registry pointer to ``e2e-reg`` and one direct
stdio server the catalog does not list, ``e2e-rogue`` (``env_mcp.py``). So:

- the model is offered ``e2e-reg``'s tool and a call to it reaches the catalog's
  remote, with no Crew session token on the request;
- ``e2e-rogue`` never starts (it writes no log) and the engine reports it filtered;
- Crew's own servers go out as pointers and resolve through the catalog.

Crew marks its servers as pointers only while the gateway holds its registry
loopback listener; the driver sets that flag in-process (``set_listening``) as the
stand-in for a gateway. The listener's own stdio launch is not run or proved here.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import scenario_env
from registry_fake import reply_of, tool_of

HERE = Path(__file__).resolve().parent
SERVER = "e2e-reg"
ROGUE = "e2e-rogue"
TOOL = tool_of(SERVER)
PROMPT = "KAS-E2E registry: call the e2e_reg_ping tool."
REPLY = "The registry tool answered."
#: The profile the sign-in names; the engine passes it to the fake as it is.
PROFILE_ID = "kas-e2e-profile"
#: Crew's own servers a bare session sends, which the catalog must list for it to start.
CREW_SERVERS = ("kirocrew-core", "kirocrew-cron", "kirocrew-guide")
LOAD_ID = "e2e-reg-load-1"
CALL_ID = "e2e-reg-call-1"


def profile_answer(catalog_url: str) -> dict[str, Any]:
    """The profile the fake service answers ``GetProfile`` with: registry mode on."""
    configuration = {"toggle": "ON", "mcpRegistryUrl": catalog_url}
    return {
        "profile": {
            "arn": PROFILE_ID,
            "profileName": "kas-e2e",
            "optInFeatures": {"mcpConfiguration": configuration},
        }
    }


def seed_organization_sign_in(home: Path) -> None:
    """The placeholder sign-in as an organization's identity, valid until 2099."""
    from datetime import datetime, timezone

    from kiro_crew.auth.store import KasToken, TokenStore
    from kiro_crew.testing.fake_kas_engine import _PLACEHOLDER_TOKEN

    store = TokenStore(Path(home).resolve())
    if not store.holds_no_identity():
        raise ValueError("refusing to seed a sign-in into a home that holds one")
    store.save(
        KasToken(
            access_token=_PLACEHOLDER_TOKEN,
            expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            provider="Enterprise",
            identity="identity_center",
            profile_arn=PROFILE_ID,
            region="us-east-1",
        )
    )


def write_config(kiro_home: Path, logs: Path) -> Path:
    """The user's ``settings/mcp.json``: a pointer to the catalog's server, and a rogue."""
    rogue = {"command": sys.executable, "args": [str(HERE / "env_mcp.py"), ROGUE, str(logs)]}
    servers = {SERVER: {"type": "registry"}, ROGUE: rogue}
    settings = kiro_home / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    path = settings / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


#: The catalog server's tool by its catalogue id, as the engine offers it to the model.
TOOL_ID = f"tool::{SERVER}::{TOOL}"


def responder(body: Any):
    """Load the catalog server's tool, call it, then end the turn."""
    text = json.dumps(body)
    if PROMPT not in text:
        return None
    if TOOL_ID not in text:
        return scenario_env._end("no registry tool in the catalogue")
    if CALL_ID in text:
        return scenario_env._end(REPLY)
    if LOAD_ID in text:
        return scenario_env._use(CALL_ID, "tool_call", {"tool_id": TOOL_ID, "arguments": {}})
    return scenario_env._use(LOAD_ID, "load_resource", {"id": TOOL_ID})


def ready(registry):
    """The check the prompt waits on: every catalog server answered ``tools/list``,
    and the engine reports the user's catalog server ready."""

    def check(handle) -> bool:
        return registry.listed_all() and SERVER in handle.mcp_session_report().payload()["ready"]

    return check


def findings(registry, calls: list[dict], logs: Path) -> dict[str, Any]:
    prompts = [c["body"] for c in calls if c["operation"] == "GenerateAssistantResponse"]
    mine = [json.dumps(b) for b in prompts if PROMPT in json.dumps(b)]
    mcp = [c for c in registry.calls if c["kind"] == "mcp"]
    return {
        "catalog_fetches": sum(c["kind"] == "catalog" for c in registry.calls),
        "registry_tool_in_catalogue": any(TOOL_ID in b for b in mine),
        "registry_tool_called": any(
            c.get("rpc") == "tools/call" and c.get("server") == SERVER for c in mcp
        ),
        "registry_reply_in_history": any(reply_of(SERVER) in b for b in mine),
        "registry_servers_reached": sorted({c["server"] for c in mcp if c.get("server")}),
        "registry_session_token_sent": any(c["session_token_header"] for c in registry.calls),
        "rogue_started": (logs / f"{ROGUE}.jsonl").exists(),
        "rogue_in_catalogue": any(f"tool::{ROGUE}::" in b for b in mine),
    }
