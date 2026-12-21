"""Bitbucket Server chip reads: a failed build read keeps the chip's CI glyph.

The sidebar chip reads a pull request's lifecycle, then its head commit's build
statuses. When the build read alone fails (a timeout, a 5xx, a 404), the chip
keeps the CI glyph an earlier read knew, as GitHub's chip read does. A complete
answer with no builds, and a refused configured token, still clear it. The stubbed
instance and its fixtures come from ``test_source_providers_bitbucket_server``.
"""

from __future__ import annotations

import asyncio

import pytest
from test_source_providers_bitbucket_server import (  # noqa: F401  (fixtures, by name)
    BUILDS_DOC,
    HEAD,
    PR_URL,
    REST,
    TOKEN_VALUE,
    _cold_allowlists,
    _Instance,
    _isolated_caches,
    _routes,
    config_file,
    listed,
    vault,
)

from kiro_crew.dashboard.source_providers import (
    bitbucket_server,
    cache,
    chip_refresh,
    chip_status,
    links,
)

BUILDS_API = f"{REST}/build-status/1.0/commits/{HEAD}?limit=100"


@pytest.fixture
def chip_reads(config_file, listed, vault, monkeypatch):  # noqa: F811
    """Background chip reads of PR_URL on a chip cache of their own.

    Returns the stubbed instance, the status deltas sent (each one makes an open
    panel refetch the pull request) and the full payloads dropped.
    """
    for name in (
        "_check_cache",
        "_check_generations",
        "_check_forced_at",
        "_check_not_a_change",
        "_check_flap",
    ):
        monkeypatch.setattr(chip_status, name, {})
    for name in ("_check_inflight", "_check_force_pending", "_check_flap_damped"):
        monkeypatch.setattr(chip_status, name, set())
    monkeypatch.setattr(chip_status, "_status_delta_sinks", set())
    stub = _Instance(_routes())
    monkeypatch.setattr(bitbucket_server, "ClientSession", stub.session)
    deltas: list[dict[str, str]] = []
    dropped: list[str] = []

    async def drop(url: str) -> None:
        dropped.append(url)

    monkeypatch.setattr(cache, "_invalidate_full_payload_cache", drop)
    chip_status.register_status_delta_sink(deltas.append)
    return stub, deltas, dropped


def _time_out_builds(url: str) -> None:
    if url == BUILDS_API:
        raise asyncio.TimeoutError


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [503, 404, "timeout"])
async def test_a_failed_build_read_keeps_the_chip_ci_glyph(chip_reads, failure) -> None:
    stub, deltas, dropped = chip_reads
    known = {"state": "open", "ci": "failed"}
    await chip_refresh._refresh_check_status(PR_URL)
    assert chip_status.get_cached_check_status(PR_URL) == known

    if failure == "timeout":
        stub.on_get = _time_out_builds
    else:
        stub.routes[BUILDS_API] = (failure, {"errors": []})
    await chip_refresh._refresh_check_status(PR_URL)
    assert chip_status.get_cached_check_status(PR_URL) == known

    stub.on_get = None
    stub.routes[BUILDS_API] = (200, BUILDS_DOC)
    await chip_refresh._refresh_check_status(PR_URL)
    assert chip_status.get_cached_check_status(PR_URL) == known
    # Only the first read changed anything: one delta, one dropped payload.
    assert (len(deltas), len(dropped)) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("builds", "token", "expected"),
    [
        # A complete answer with no builds is real news: the glyph clears.
        pytest.param(
            (200, {"isLastPage": True, "values": []}), True, {"state": "open"}, id="no-builds"
        ),
        # The instance refused the configured token, which a retry does not mend.
        pytest.param((401, {"errors": []}), True, {"state": "open"}, id="401-token"),
        pytest.param((403, {"errors": []}), True, {"state": "open"}, id="403-token"),
        # No token stored: the whole read fails as not configured.
        pytest.param((401, {"errors": []}), False, {"state": "open", "ci": "failed"}, id="401"),
        pytest.param((403, {"errors": []}), False, {"state": "open", "ci": "failed"}, id="403"),
    ],
)
async def test_no_builds_and_a_refused_build_read_read_as_before(
    chip_reads, vault, builds, token, expected  # noqa: F811
) -> None:
    stub, _deltas, _dropped = chip_reads
    if token:
        vault[bitbucket_server.GLOBAL_TOKEN_NAME] = TOKEN_VALUE
    await chip_refresh._refresh_check_status(PR_URL)
    assert chip_status.get_cached_check_status(PR_URL) == {"state": "open", "ci": "failed"}

    stub.routes[BUILDS_API] = builds
    await chip_refresh._refresh_check_status(PR_URL)
    assert chip_status.get_cached_check_status(PR_URL) == expected


@pytest.mark.asyncio
async def test_an_open_panel_and_the_chip_agree_through_a_failed_build_read(chip_reads) -> None:
    stub, deltas, dropped = chip_reads
    await chip_refresh._refresh_check_status(PR_URL)
    stub.routes[BUILDS_API] = (503, {"errors": []})

    # The open panel reads the whole pull request during the blip, then the chip refreshes.
    payload = await bitbucket_server.PROVIDER.fetch_full(links.parse_source_url(PR_URL))
    assert payload["failedSections"] == ["checks"]
    chip_status.record_full_payload_status(PR_URL, dict(payload))
    await chip_refresh._refresh_check_status(PR_URL)

    assert chip_status.get_cached_check_status(PR_URL) == {"state": "open", "ci": "failed"}
    assert (len(deltas), len(dropped)) == (1, 1)
