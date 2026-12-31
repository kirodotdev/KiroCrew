"""``POST /api/mcp/apply`` reports a change that is not an object instead of raising.

Phases 0 and 1 of ``api_mcp_apply`` already skip a change that is not an object,
but the write loop read each change with ``.get`` and raised (500).

Every filesystem seam is redirected into ``tmp_path`` by the shared ``sandbox``
fixture; nothing touches the real ``~/.kiro``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _payload, _request

from kiro_crew.dashboard.handlers import mcp as mcp_mod


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["srv", None, 5])
async def test_apply_reports_a_change_that_is_not_an_object(
    sandbox: SimpleNamespace, change: object
) -> None:
    try:
        resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    except AttributeError as exc:  # main reads the change with .get and raises (500)
        pytest.fail(f"apply raised on a non-object change: {exc}")

    assert resp.status == 200, _payload(resp)
    assert {"error": "change must be an object", "change": change} in _payload(resp).get(
        "results", []
    )


@pytest.mark.asyncio
async def test_a_server_signed_in_with_a_stored_token_is_not_shared(
    sandbox: SimpleNamespace,
) -> None:
    """Its entry names the vault, which no other program reads: the copy could never sign in."""
    from kiro_crew.connections import access_token as tokens
    from kiro_crew.connections import get_provider

    provider = get_provider("github")
    assert provider is not None
    entry = tokens.token_entry(provider, None)
    store, shared = mcp_mod._kirocrew_mcp_json(), mcp_mod._global_mcp_json()
    for path in (store, shared):
        path.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"mcpServers": {"github": entry}}), encoding="utf-8")
    shared.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    share = {"name": "github", "kirocrew": True, "kiroGlobal": True}

    before = store.read_text(encoding="utf-8")
    refused = await mcp_mod.api_mcp_apply(_request({"changes": [share]}))
    assert (refused.status, _payload(refused)["code"]) == (409, "mcp_server_token_not_shared")
    assert store.read_text(encoding="utf-8") == before
    assert json.loads(shared.read_text(encoding="utf-8")) == {"mcpServers": {}}

    # The switch for Kiro Crew itself works as before, and so does taking a copy back out.
    off = {"name": "github", "kirocrew": False, "kiroGlobal": False}
    assert (await mcp_mod.api_mcp_apply(_request({"changes": [off]}))).status == 200
    shared.write_text(json.dumps({"mcpServers": {"github": entry}}), encoding="utf-8")
    assert (await mcp_mod.api_mcp_apply(_request({"changes": [share]}))).status == 200
