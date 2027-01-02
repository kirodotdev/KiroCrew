"""MCP discovery: a bare ``401`` that the server's well-known metadata explains.

An OAuth server may answer the probe's tokenless ``initialize`` with a ``401``
and no ``WWW-Authenticate`` header (a gateway in front of it can rename the
header). The probe then reads the protected-resource metadata at its well-known
path, and only a document covering this server marks the row as needing a
sign-in. The metadata fetch (``mcp_oauth_discovery._fetch_json``) is replaced by a
table, so nothing leaves the process.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)

from kiro_crew.mcp_discovery import (
    McpServerInfo,
    _probe_cache,
    _probe_remote,
    advertises_protected_resource,
)

_URL = "https://mcp.example.test/mcp"
_PATH_DOC = "https://mcp.example.test/.well-known/oauth-protected-resource/mcp"
_ROOT_DOC = "https://mcp.example.test/.well-known/oauth-protected-resource"
_METADATA = {"resource": _URL, "authorization_servers": ["https://auth.example.test/"]}


def _documents(table: dict[str, object]) -> tuple[AsyncMock, list[str]]:
    """A ``_fetch_json`` stand-in serving *table*; any other url fails like a 404."""
    asked: list[str] = []

    async def _fetch(url: str) -> object:
        asked.append(url)
        if url not in table:
            raise ValueError(f"{url} returned HTTP 404, expected 200")
        return table[url]

    return AsyncMock(side_effect=_fetch), asked


async def _probe_bare_401(
    table: dict[str, object],
    challenge: str | None = None,
    headers: dict[str, str] | None = None,
    status: int = 401,
    runs_headers_helper: bool = False,
):
    resp = MagicMock()
    resp.status = status
    resp.headers = {"WWW-Authenticate": challenge} if challenge else {}
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.post = MagicMock(return_value=resp)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    fetch, asked = _documents(table)
    with (
        patch("kiro_crew.mcp_discovery.aiohttp.ClientSession", return_value=session),
        patch("kiro_crew.mcp_discovery._runtime_grant_present", AsyncMock(return_value=False)),
        patch("kiro_crew.mcp_oauth_discovery._fetch_json", fetch),
    ):
        row = await _probe_remote(
            McpServerInfo(
                name="remote",
                url=_URL,
                headers=headers or {},
                runs_headers_helper=runs_headers_helper,
            )
        )
    return row, asked


class TestBareUnauthorized:
    def setup_method(self) -> None:
        _probe_cache.clear()

    def teardown_method(self) -> None:
        _probe_cache.clear()

    @pytest.mark.asyncio
    async def test_path_inserted_metadata_marks_the_row_as_needing_a_sign_in(self) -> None:
        row, asked = await _probe_bare_401({_PATH_DOC: _METADATA})

        assert row.status == "needs_auth"
        assert row.auth_challenge is True
        assert row.auth_grant_present is False
        assert row.to_dict()["authChallenge"] is True
        assert asked == [_PATH_DOC]

    @pytest.mark.asyncio
    async def test_root_metadata_is_the_fallback(self) -> None:
        row, asked = await _probe_bare_401({_ROOT_DOC: _METADATA})

        assert row.auth_challenge is True
        assert asked == [_PATH_DOC, _ROOT_DOC]

    @pytest.mark.asyncio
    async def test_metadata_for_another_server_is_not_evidence(self) -> None:
        other = {**_METADATA, "resource": "https://other.example.test/mcp"}
        row, _ = await _probe_bare_401({_PATH_DOC: other, _ROOT_DOC: other})

        assert row.status == "needs_auth"
        assert row.auth_challenge is False
        assert "authChallenge" not in row.to_dict()

    @pytest.mark.asyncio
    async def test_root_metadata_for_a_sibling_path_is_not_evidence(self) -> None:
        """Same origin, other endpoint: the root document says nothing about this one."""
        sibling = {**_METADATA, "resource": "https://mcp.example.test/oauth-mcp"}
        row, asked = await _probe_bare_401({_ROOT_DOC: sibling})

        assert row.status == "needs_auth"
        assert row.auth_challenge is False
        assert asked == [_PATH_DOC, _ROOT_DOC]

    @pytest.mark.asyncio
    async def test_no_metadata_keeps_the_row_unverified(self) -> None:
        row, asked = await _probe_bare_401({})

        assert row.status == "needs_auth"
        assert row.auth_challenge is False
        assert asked == [_PATH_DOC, _ROOT_DOC]

    @pytest.mark.asyncio
    async def test_a_header_challenge_needs_no_lookup(self) -> None:
        row, asked = await _probe_bare_401({}, challenge='Bearer scope="openid"')

        assert row.auth_challenge is True
        assert asked == []


class TestKeyInAnotherHeader:
    """A key sent in a header other than ``Authorization`` that the server refused.

    A server with no sign-in to offer cannot be signed in to, so the row reads as a
    refused key: an ``HTTP 401`` error, which the page offers to fix by editing
    the header and which counts toward the server's failure streak.
    """

    def setup_method(self) -> None:
        _probe_cache.clear()

    def teardown_method(self) -> None:
        _probe_cache.clear()

    @pytest.mark.asyncio
    async def test_a_refused_key_with_no_sign_in_on_offer_is_an_error(self) -> None:
        row, asked = await _probe_bare_401({}, headers={"X-Api-Key": "kc-61286-expired-key"})

        assert row.status == "error"
        assert row.error == "HTTP 401"
        assert asked == [_PATH_DOC, _ROOT_DOC]
        assert "kc-61286-expired-key" not in str(row.to_dict())

    @pytest.mark.asyncio
    async def test_a_server_that_offers_a_sign_in_still_needs_one(self) -> None:
        """An OAuth server can be sent a plain header too; the sign-in is what it wants."""
        row, _ = await _probe_bare_401({_PATH_DOC: _METADATA}, headers={"X-Region": "eu"})

        assert row.status == "needs_auth"
        assert row.auth_challenge is True

    @pytest.mark.asyncio
    async def test_a_header_challenge_still_needs_a_sign_in(self) -> None:
        row, _ = await _probe_bare_401(
            {}, challenge='Bearer scope="openid"', headers={"X-Region": "eu"}
        )

        assert row.status == "needs_auth"

    @pytest.mark.asyncio
    async def test_an_unfilled_reference_supplied_no_key(self, monkeypatch) -> None:
        monkeypatch.delenv("KC_61286_UNSET", raising=False)
        row, _ = await _probe_bare_401({}, headers={"X-Api-Key": "${KC_61286_UNSET}"})

        assert row.status == "needs_auth"
        assert row.error == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403])
    async def test_a_challenge_too_thin_to_sign_in_with_still_needs_a_sign_in(self, status) -> None:
        """A realm-only ``Bearer`` challenge offers no scope, yet it asks for a sign-in."""
        row, _ = await _probe_bare_401(
            {}, challenge='Bearer realm="mcp"', headers={"X-Region": "eu"}, status=status
        )

        assert row.status == "needs_auth"
        assert row.error == ""

    @pytest.mark.asyncio
    async def test_a_headers_helper_entry_sent_no_key(self) -> None:
        """The probe does not run the helper, so the credential it supplies never left."""
        row, _ = await _probe_bare_401({}, headers={"X-Tenant": "acme"}, runs_headers_helper=True)

        assert row.status == "needs_auth"
        assert row.error == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "headers",
        [{"Accept": "application/json"}, {"Content-Type": "text/plain"}, {"X-Api-Key": "  "}],
    )
    async def test_a_header_the_probe_overwrote_or_left_blank_is_no_key(self, headers) -> None:
        row, _ = await _probe_bare_401({}, headers=headers)

        assert row.status == "needs_auth"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", ["kc-61286-expired-key", "1"])
    async def test_the_page_offers_fix_key_with_no_quarantine_record(self, key) -> None:
        """The hint comes from the probe's own answer, read before redaction.

        With the quarantine threshold at 0 the store keeps no record, and a key of
        ``1`` redacts the ``1`` out of ``HTTP 401`` in every copy of the text.
        """
        from kiro_crew.dashboard.handlers import mcp as mcp_mod

        row, _ = await _probe_bare_401({}, headers={"X-Api-Version": key})
        assert row.status == "error"
        rows: list[dict] = [row.to_dict()]
        with patch.object(mcp_mod.mcp_quarantine, "snapshot", return_value={}):
            mcp_mod._annotate_quarantine(rows, [row])

        assert rows[0]["lastErrorHint"] == "auth_rejected"
        if len(key) > 1:
            assert key not in str(rows[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "document",
    [
        {"resource": _URL},
        {"resource": _URL, "authorization_servers": []},
        {"resource": _URL, "authorization_servers": ["http://auth.example.test/"]},
        {"resource": "http://mcp.example.test/mcp", "authorization_servers": ["https://a.test/"]},
    ],
)
async def test_anything_short_of_metadata_for_this_server_is_not_evidence(document) -> None:
    fetch, _ = _documents({_PATH_DOC: document, _ROOT_DOC: document})
    with patch("kiro_crew.mcp_oauth_discovery._fetch_json", fetch):
        assert await advertises_protected_resource(_URL) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resource",
    [
        "https://mcp.example.test/mcp/",
        "https://MCP.example.test:443/mcp",
        ["https://mcp.example.test/other", "https://mcp.example.test/mcp"],
    ],
)
async def test_the_same_endpoint_in_another_spelling_is_evidence(resource) -> None:
    fetch, _ = _documents({_ROOT_DOC: {**_METADATA, "resource": resource}})
    with patch("kiro_crew.mcp_oauth_discovery._fetch_json", fetch):
        assert await advertises_protected_resource(_URL) is True
