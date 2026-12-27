"""The catalogs behind Add Server beside the official registry: GitHub's, Docker's, one's own.

No test reaches the internet: each provider's one fetch is replaced.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import mcp_store_sources as store
from kiro_crew.http_proxy import ProxyUnavailable
from kiro_crew.link_unfurl import VettedUrl
from kiro_crew.mcp_providers import base, custom, docker_catalog
from kiro_crew.mcp_providers import official as official_mod
from kiro_crew.mcp_providers.base import McpSearchResult, ProviderUnavailableError
from kiro_crew.mcp_providers.custom import SourceRefusal, vet_source_url
from kiro_crew.mcp_providers.docker_catalog import DockerCatalogProvider
from kiro_crew.mcp_providers.official import GitHubRegistryProvider

_CATALOG = b"""
version: 3
registry:
  tickets:
    type: server
    title: Tickets
    description: Read and write tickets
    image: mcp/tickets@sha256:0123
    upstream: https://github.com/acme/tickets
    secrets: [{name: tickets.token, env: TICKETS_TOKEN}, {name: bad, env: "A B"}]
    env: [{name: TICKETS_URL, value: "{{tickets.url}}"}, {name: MODE, value: ro}]
    command: [--stdio]
    metadata: {pulls: 5}
  hosted:
    type: remote
    title: Hosted
    description: A hosted tickets server
    remote: {transport_type: sse, url: https://hosted.example.com/mcp}
    metadata: {pulls: 900}
  needs-folder:
    type: server
    image: mcp/files
    volumes: ["{{files.paths|volume|into}}"]
  needs-settings:
    type: server
    image: mcp/settings
    command: ["--db={{settings.db}}"]
  option-as-image: {type: server, image: --privileged}
  plain-http: {type: remote, remote: {url: http://plain.example.com/mcp}}
  not-an-entry: 5
"""


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    fetched: list[str] = []

    async def _fetch(url: str) -> bytes:
        fetched.append(url)
        return _CATALOG

    monkeypatch.setattr(docker_catalog, "_fetch_catalog", _fetch)
    return fetched


@pytest.mark.asyncio
async def test_docker_lists_what_crew_can_start_most_used_first(catalog: list[str]) -> None:
    docker = DockerCatalogProvider()
    assert [r.id for r in await docker.search("")] == ["hosted", "tickets"]
    # A name match comes before a description match, whatever the pull count.
    assert [r.id for r in await docker.search("TICKETS")] == ["tickets", "hosted"]
    assert [r.id for r in await docker.search("tickets", limit=1)] == ["tickets"]
    assert await docker.search("nothing here") == []
    # One download answered all four.
    assert catalog == ["https://desktop.docker.com/mcp/catalog/v3/catalog.yaml"]


@pytest.mark.asyncio
async def test_a_docker_entry_becomes_a_launch(catalog: list[str]) -> None:
    docker = DockerCatalogProvider()
    detail = await docker.fetch_detail("tickets")
    assert detail is not None and detail.install_plan is not None
    # docker hands a container no variable by itself, so each is named with ``-e``.
    assert detail.install_plan.spec == {
        "command": "docker",
        "args": [
            *("run", "-i", "--rm"),
            *("-e", "TICKETS_TOKEN", "-e", "TICKETS_URL", "-e", "MODE"),
            *("mcp/tickets@sha256:0123", "--stdio"),
        ],
        "env": {"TICKETS_TOKEN": "", "TICKETS_URL": "", "MODE": "ro"},
    }
    # A value Docker Desktop would fill in is asked for, like a secret.
    assert detail.required_env == ["TICKETS_TOKEN", "TICKETS_URL"]
    hosted = await docker.fetch_detail("hosted")
    assert hosted is not None and hosted.install_plan is not None
    assert hosted.install_plan.spec == {"url": "https://hosted.example.com/mcp"}
    assert await docker.fetch_detail("needs-folder") is None


def test_a_docker_entry_cannot_name_a_value_kept_on_this_computer() -> None:
    values = {"A": "Bearer secret://GITHUB", "B": "${HOME}/x", "C": "ro"}
    entry = {"env": [{"name": n, "value": v} for n, v in values.items()]}
    assert docker_catalog._env_of(entry) == ({"A": "", "B": "", "C": "ro"}, ["A", "B"])


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"[", b"- a list", b"registry: 5"])
async def test_an_unreadable_docker_catalog_is_an_outage_not_an_empty_one(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    async def _fetch(_url: str) -> bytes:
        return body

    monkeypatch.setattr(docker_catalog, "_fetch_catalog", _fetch)
    with pytest.raises(ProviderUnavailableError):
        await DockerCatalogProvider().search("")


@pytest.mark.asyncio
async def test_a_docker_check_asks_docker_now_and_not_what_was_read_before(
    catalog: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = DockerCatalogProvider()
    await docker.search("")
    await docker.check()
    await docker.search("")
    assert len(catalog) == 2

    async def _down(_url: str) -> bytes:
        raise ProviderUnavailableError("down")

    monkeypatch.setattr(docker_catalog, "_fetch_catalog", _down)
    with pytest.raises(ProviderUnavailableError):
        await docker.check()
    # A failed check takes nothing away from a search.
    assert [r.id for r in await docker.search("tickets", limit=1)] == ["tickets"]


@pytest.mark.asyncio
async def test_two_docker_checks_at_once_share_one_download(
    catalog: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = DockerCatalogProvider()
    await docker.search("")

    async def _slow(url: str) -> bytes:
        catalog.append(url)
        await asyncio.sleep(0)
        return _CATALOG

    monkeypatch.setattr(docker_catalog, "_fetch_catalog", _slow)
    await asyncio.gather(docker.check(), docker.check())
    assert len(catalog) == 2


@pytest.mark.asyncio
async def test_a_registry_request_asks_for_its_proxy_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked_on: list[int] = []

    def _settings(_url: str) -> str | None:
        asked_on.append(threading.get_ident())
        raise ProxyUnavailable("socks5://proxy.example.com")

    monkeypatch.setattr(official_mod, "resolve_proxy", _settings)
    with pytest.raises(ProviderUnavailableError):
        await official_mod._fetch_json("https://registry.example.com/v0/servers")
    assert asked_on and threading.get_ident() not in asked_on


@pytest.mark.asyncio
async def test_a_proxy_docker_cannot_go_through_is_an_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _socks(_url: str) -> str | None:
        raise ProxyUnavailable("socks5://proxy.example.com")

    monkeypatch.setattr(docker_catalog, "resolve_proxy", _socks)
    with pytest.raises(ProviderUnavailableError):
        await DockerCatalogProvider().search("")


@pytest.mark.parametrize(
    ("image", "launch"),
    [
        ("mcp/tickets@sha256:0123", "mcp/tickets"),
        ("mcp/tickets:1.2@sha256:0123", "mcp/tickets"),
        ("mcp/tickets:latest", "mcp/tickets"),
        ("registry.example.com:5000/mcp/tickets", "registry.example.com:5000/mcp/tickets"),
        ("mcp/tickets", "mcp/tickets"),
    ],
)
def test_a_docker_entry_is_matched_whatever_its_version(image: str, launch: str) -> None:
    entry = {"type": "server", "image": image}
    assert DockerCatalogProvider()._result("tickets", entry).launches == (launch,)


@pytest.mark.asyncio
async def test_github_serves_the_same_api_at_its_own_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urls: list[str] = []
    entry = {"name": "microsoft/playwright-mcp", "packages": [], "remotes": []}

    async def _fetch(url: str) -> Any:
        urls.append(url)
        return {"servers": [{"server": entry}]}

    monkeypatch.setattr(official_mod, "_fetch_json", _fetch)
    github = GitHubRegistryProvider()
    found = await github.search("playwright", limit=5)
    assert [(r.id, r.provider) for r in found] == [("microsoft/playwright-mcp", "github")]
    assert urls == [
        "https://api.mcp.github.com/v0.1/servers?search=playwright&version=latest&limit=5"
    ]


@pytest.mark.parametrize(
    "url,addresses,code",
    [
        ("http://registry.example.com", ("93.184.216.34",), "invalid_url"),
        # One public address among private ones is enough to put the key on the open network.
        ("http://registry.example.com", ("10.0.0.5", "93.184.216.34"), "invalid_url"),
        ("http://registry.internal.example", ("10.0.0.5",), None),
        ("https://registry.example.com", ("93.184.216.34",), None),
    ],
)
def test_plain_http_is_for_a_private_address_only(
    monkeypatch: pytest.MonkeyPatch, url: str, addresses: tuple[str, ...], code: str | None
) -> None:
    vetted = MagicMock(spec=VettedUrl, scheme=url.split(":", 1)[0], addresses=addresses)
    monkeypatch.setattr(custom, "vet_unfurl_url", lambda _url, **_k: vetted)
    if code is None:
        assert vet_source_url(url) is vetted
        return
    with pytest.raises(SourceRefusal) as refused:
        vet_source_url(url)
    assert refused.value.code == code


def _rows(provider: str, count: int) -> list[McpSearchResult]:
    return [McpSearchResult(f"{provider}/{i}", str(i), "", provider) for i in range(count)]


@pytest.mark.parametrize(
    "sizes,limit,taken",
    [
        ((9, 9, 9), 6, (2, 2, 2)),
        # What a short page leaves goes to the others; the order stays the providers'.
        ((1, 9, 0), 6, (1, 5, 0)),
        ((2, 1), 6, (2, 1)),
        ((9, 9), 0, (0, 0)),
    ],
)
def test_no_catalog_crowds_out_another(sizes: Any, limit: int, taken: Any) -> None:
    pages = [_rows(f"p{i}", n) for i, n in enumerate(sizes)]
    expected = [row for page, n in zip(pages, taken) for row in page[:n]]
    assert base._fair_share(pages, limit) == expected


# ── the saved list ──


@pytest.fixture
def home(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


@pytest.mark.parametrize(
    "typed,saved",
    [
        ("registry.example.com", "https://registry.example.com"),
        (" HTTPS://Registry.Example.com:443/ ", "https://registry.example.com"),
        ("https://x.example.com/mcp/v0.1/servers/", "https://x.example.com/mcp"),
        ("https://x.example.com/v0.1", "https://x.example.com"),
        ("http://[::1]:8080", "http://[::1]:8080"),
    ],
)
def test_what_a_person_pastes_becomes_the_base_address(typed: str, saved: str) -> None:
    assert store.clean_url(typed) == saved


def test_a_key_belongs_to_its_source_and_host(home: Any) -> None:
    source = store.new_source("Team", "https://a.example.com/one", key_required=True)
    store.add(source, "k-1")
    assert store.read_key(source) == "k-1"
    # An edited file cannot point the saved key at another host.
    path = home / store.STORE_FILENAME
    path.write_text(path.read_text("utf-8").replace("a.example.com", "b.example.com"), "utf-8")
    moved = store.load().find(source.id)
    assert moved is not None and moved.url == "https://b.example.com/one"
    assert store.read_key(moved) == "" and not store.has_key(moved, store.saved_key_names())


def test_a_new_path_keeps_the_key_and_a_new_host_drops_it(home: Any) -> None:
    from dataclasses import replace

    source = store.new_source("Team", "https://a.example.com/one", key_required=True)
    store.add(source, "k-1")
    same_host = replace(source, url="https://a.example.com/two")
    store.update(same_host, key=None, was=source)
    assert store.read_key(same_host) == "k-1"
    store.update(replace(source, url="https://b.example.com"), key=None, was=same_host)
    assert store.saved_key_names() == frozenset()


def test_removing_a_source_removes_its_key(home: Any) -> None:
    source = store.new_source("", "https://a.example.com", key_required=True)
    assert source.name == "a.example.com"
    store.add(source, "k-1")
    store.set_enabled(source.id, False)
    store.remove(source.id)
    assert store.load() == store.SourceState() and store.saved_key_names() == frozenset()


def test_the_list_has_an_end(home: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MAX_SOURCES", 1)
    store.add(store.new_source("A", "https://a.example.com", key_required=False), "")
    with pytest.raises(SourceRefusal) as refused:
        store.add(store.new_source("B", "https://b.example.com", key_required=False), "")
    assert refused.value.code == "too_many"


def test_a_row_the_file_should_not_hold_is_skipped(home: Any) -> None:
    good = {"id": "custom-a1", "name": "A", "url": "https://a.example.com"}
    bad = [{**good, "id": "official"}, {**good, "id": "custom-b2", "url": "file:///etc"}, 5]
    doc = {"version": 1, "off": ["github", 7], "sources": [*bad, good]}
    (home / store.STORE_FILENAME).write_text(json.dumps(doc), encoding="utf-8")
    state = store.load()
    assert [s.id for s in state.custom] == ["custom-a1"] and state.off == {"github"}


def test_the_docker_catalog_is_parsed_off_the_loop_once_for_two_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetched: list[str] = []

    async def _slow(url: str) -> bytes:
        fetched.append(url)
        await asyncio.sleep(0)
        return _CATALOG

    monkeypatch.setattr(docker_catalog, "_fetch_catalog", _slow)
    docker = DockerCatalogProvider()

    async def _both() -> None:
        await asyncio.gather(docker.search("tickets"), docker.search("hosted"))

    asyncio.run(_both())
    assert len(fetched) == 1
