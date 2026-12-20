"""A Connect with no kiro-cli that only "Remember MCP sign-ins" keeps off the KAS engine.

The mint's failure handler names that setting (``mint_saved_sign_in_off``) instead of
``mint_kiro_cli_missing``, through ``mint_kas.only_saving_keeps_off_kas``.
"""

from __future__ import annotations

import connections_mint_helpers
import pytest
from connections_mint_helpers import _URL, _state_only

from kiro_crew.connections import mint

# The shared fixtures, bound here by name so pytest registers them for this module.
_isolated_mint = connections_mint_helpers._isolated_mint
protected_pids = connections_mint_helpers.protected_pids


@pytest.mark.asyncio
async def test_a_connect_kept_off_kas_only_by_saving_names_that_setting(
    monkeypatch: pytest.MonkeyPatch,
):
    """With "Remember MCP sign-ins" off, a bare entry on a KAS host minted on kiro-cli;
    with no kiro-cli the card names the setting rather than an install step."""
    from kiro_crew import mcp_grant_kas
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.connections import status as conn_status

    async def _no_kiro_cli(**_kw):
        return None

    monkeypatch.setattr(mcp_grant_kas, "persistence_setting", lambda: False)
    monkeypatch.setattr(conn_status, "chat_backend_is_kas", lambda: True)
    monkeypatch.setattr(mint, "_acp_client_factory", lambda: AcpClient)
    monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_kiro_cli)

    await mint.start_oauth_mint("notion", _URL, pinned={"type": "http", "url": _URL})

    assert _state_only(mint.pending_mint_for("notion")) == {
        "state": "failed",
        "reason": "mint_saved_sign_in_off",
    }


@pytest.mark.parametrize(
    ("entry", "kas", "saving", "expected"),
    [
        ({"url": _URL}, True, False, True),
        ({"url": _URL}, True, True, False),
        ({"url": _URL}, True, None, False),
        ({"url": _URL}, False, False, False),
        ({"url": _URL, "headers": {"X": "1"}}, True, False, False),
        ({"url": _URL, "oauth": {"clientId": "c"}}, True, False, False),
    ],
    ids=["saving-off", "saving-on", "config-degraded", "chats-off-kas", "headers", "oauth-block"],
)
def test_only_saving_keeps_off_kas_names_that_one_cause(
    monkeypatch: pytest.MonkeyPatch, entry: dict, kas: bool, saving: bool | None, expected: bool
):
    from kiro_crew import mcp_grant_kas
    from kiro_crew.connections import mint_kas
    from kiro_crew.connections import status as conn_status

    monkeypatch.setattr(mcp_grant_kas, "persistence_setting", lambda: saving)
    monkeypatch.setattr(conn_status, "chat_backend_is_kas", lambda: kas)
    assert mint_kas.only_saving_keeps_off_kas("owner-added", entry) is expected


@pytest.mark.parametrize(
    ("pins", "expected"),
    [(False, "mint_saved_sign_in_off"), (True, "mint_saved_sign_in_off_local")],
    ids=["base-file", "overlay-owns-it"],
)
def test_the_reason_names_the_overlay_when_it_owns_the_switch(
    monkeypatch: pytest.MonkeyPatch, pins: bool, expected: str
):
    """The Settings toggle cannot save over ``config.local.json``, so the card needs
    its own reason to name the file instead of the toggle."""
    from kiro_crew.config import loader
    from kiro_crew.connections import mint_kas

    monkeypatch.setattr(mint_kas, "only_saving_keeps_off_kas", lambda *_a, **_k: True)
    monkeypatch.setattr(loader, "overlay_pins", lambda *path: pins)
    assert mint_kas.saved_sign_in_off_reason("notion") == expected


def test_no_reason_when_saving_is_not_the_cause(monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.connections import mint_kas

    monkeypatch.setattr(mint_kas, "only_saving_keeps_off_kas", lambda *_a, **_k: False)
    assert mint_kas.saved_sign_in_off_reason("notion") is None


def test_only_saving_keeps_off_kas_never_raises(monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.connections import mint_kas

    def _boom(_slug):
        raise OSError("spec unreadable")

    monkeypatch.setattr(mint_kas, "_configured_entry", _boom)
    monkeypatch.setattr(mint_kas, "get_provider", lambda _slug: None)
    assert mint_kas.only_saving_keeps_off_kas("notion") is False
