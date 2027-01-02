"""Live-preview frame only for CloudFront hosts this install deployed.

A ``*.cloudfront.net`` host shape is not proof of a deploy: any AWS account can
make one, and an agent can write ``webapp_metadata.deploy_target.public_url``.
The card frames a remote site only when the gateway answers ``remote_framable``
with the vetted ``remote_url``, which needs the host in the gateway-owned
deployed-hosts record (written from deploy results and the owner's own site
listing). These tests stub the HEAD probe; no request leaves the process.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers import webapp_preview as wp
from kiro_crew.deploy import deployed_hosts
from kiro_crew.deploy import handlers as deploy_handlers
from kiro_crew.deploy import handlers_sites

OWN = "https://d1ownsite0000.cloudfront.net/app/"
FOREIGN = "https://dforeign00000.cloudfront.net/app/"


@pytest.fixture
def store(tmp_path: Path, monkeypatch):
    path = tmp_path / "deployed-hosts" / "hosts.json"
    monkeypatch.setattr(deployed_hosts, "_store_path", lambda: path)
    monkeypatch.setattr(wp, "_FRAMABLE_CACHE", {})
    monkeypatch.setattr(wp, "_REMOTE_FRAME_SUPPORTED", True)
    heads: list[str] = []

    class _Resp:
        headers: dict[str, str] = {}
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def head(self, url, allow_redirects=False, *, proxy=None):
            heads.append(url)
            return _Resp()

    monkeypatch.setattr(wp.aiohttp, "ClientSession", lambda **kw: _Session())
    return path, heads


@pytest.mark.asyncio
async def test_foreign_cloudfront_host_is_not_framed_and_not_probed(store) -> None:
    _path, heads = store
    assert await wp._remote_framable(FOREIGN) is False
    assert heads == []


@pytest.mark.asyncio
async def test_host_this_install_deployed_is_framed(store) -> None:
    _path, heads = store
    deployed_hosts.record_deployed_urls([OWN])
    assert await wp._remote_framable(OWN) is True
    assert heads == [OWN]
    # A different path on the same deployed host is the same site.
    assert await wp._remote_framable("https://d1ownsite0000.cloudfront.net/other/") is True


@pytest.mark.asyncio
async def test_only_a_missing_record_reads_as_unrecorded(store, monkeypatch) -> None:
    """The card answers it with one listing, so no other refusal may ask for that."""
    assert await wp._remote_unrecorded(OWN) is True
    deployed_hosts.record_deployed_urls([OWN])
    assert await wp._remote_unrecorded(OWN) is False
    assert await wp._remote_unrecorded("") is False
    assert await wp._remote_unrecorded("https://example.com/") is False
    monkeypatch.setattr(wp, "_REMOTE_FRAME_SUPPORTED", False)
    assert await wp._remote_unrecorded(FOREIGN) is False


@pytest.mark.asyncio
async def test_lookalike_hosts_stay_refused_even_if_recorded(store) -> None:
    path, heads = store
    path.parent.mkdir(parents=True, exist_ok=True)
    bad = [
        "evil-cloudfront.net",
        "d1ownsite0000.cloudfront.net.evil.example",
        "user@d1ownsite0000.cloudfront.net",
    ]
    path.write_text(json.dumps(bad), encoding="utf-8")
    for url in (
        "https://evil-cloudfront.net/",
        "https://d1ownsite0000.cloudfront.net.evil.example/",
        "https://user:pw@d1ownsite0000.cloudfront.net/",
        "http://d1ownsite0000.cloudfront.net/",
    ):
        assert await wp._remote_framable(url) is False, url
    assert heads == []


def test_record_ignores_non_cloudfront_and_keeps_one_copy(store) -> None:
    path, _heads = store
    deployed_hosts.record_deployed_urls(
        [OWN, OWN, "https://example.com/", "http://dplain000000.cloudfront.net/", ""]
    )
    assert json.loads(path.read_text(encoding="utf-8")) == ["d1ownsite0000.cloudfront.net"]


def test_unreadable_record_reads_as_empty(store) -> None:
    path, _heads = store
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert deployed_hosts.is_deployed_host("d1ownsite0000.cloudfront.net") is False
    deployed_hosts.record_deployed_urls([OWN])
    assert deployed_hosts.is_deployed_host("d1ownsite0000.cloudfront.net") is True
    # The bytes that did not parse are kept beside it, not destroyed.
    (aside,) = path.parent.glob("hosts.json.corrupt-*")
    assert aside.read_text(encoding="utf-8") == "{not json"


@pytest.mark.asyncio
async def test_deployments_listing_backfills_hosts(store, monkeypatch) -> None:
    """Sites read live under the owner's own profiles (deployed before this
    change, or from another machine with the same profile) keep framing."""

    class _PosixNameOs:
        # A proxy patched through the deploy facade, never the global os.name:
        # pathlib keeps real platform behaviour for the record writer on Windows.
        name = "posix"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(deploy_handlers, "os", _PosixNameOs())
    monkeypatch.setattr(
        handlers_sites.profiles_mod,
        "load_registry",
        lambda: {"profiles": [{"name": "p1", "region": "us-east-1"}]},
    )
    monkeypatch.setattr(
        handlers_sites.engine,
        "list_sites",
        lambda profile, region: [
            {"site_id": "a", "distribution_id": "E1", "url": OWN},
            {"site_id": "b", "distribution_id": "E2", "url": ""},
        ],
    )
    # No base stack for this profile: the listing's lookup gets empty outputs and
    # never reaches a real AWS CLI.
    monkeypatch.setattr(handlers_sites.engine, "run_aws", lambda *a, **k: (0, "[]", ""))
    status, payload = await handlers_sites._do_list()
    assert status == 200 and len(payload["sites"]) == 2
    assert deployed_hosts.is_deployed_host("d1ownsite0000.cloudfront.net")
    assert await wp._remote_framable(OWN) is True


def test_the_record_lives_in_a_sealed_read_only_leaf() -> None:
    """An agent that could write the record could have a card frame a foreign site."""
    from kiro_crew import sandbox
    from kiro_crew.security.paths_lists import _WRITE_PROTECTED_HOME_PATHS

    leaf = deployed_hosts.STORE_DIRNAME
    assert leaf == "deployed-hosts"
    assert leaf in sandbox._CREW_READONLY_LEAVES
    assert leaf in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES
    assert leaf in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES
    assert any(p.endswith("/deployed-hosts") for p in _WRITE_PROTECTED_HOME_PATHS)


@pytest.mark.asyncio
async def test_native_windows_never_frames_a_remote_site(store, monkeypatch) -> None:
    """No deploy runs there and the record has no sandbox seal there."""
    _path, heads = store
    deployed_hosts.record_deployed_urls([OWN])
    monkeypatch.setattr(wp, "_REMOTE_FRAME_SUPPORTED", False)
    assert await wp._remote_framable(OWN) is False
    assert heads == []


def test_an_unreadable_record_is_not_overwritten(store, monkeypatch) -> None:
    path, _heads = store
    deployed_hosts.record_deployed_urls([OWN])
    before = path.read_bytes()
    real_read = Path.read_text

    def _denied(self, *a, **k):
        if self == path:
            raise PermissionError("denied")
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _denied)
    deployed_hosts.record_deployed_urls(["https://d2other00000.cloudfront.net/"])
    monkeypatch.setattr(Path, "read_text", real_read)
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_listing_backfills_the_shared_base_stack_host(store, monkeypatch) -> None:
    """deploy.sh publishes through the base stack, which list_sites skips."""

    class _PosixNameOs:
        name = "posix"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(deploy_handlers, "os", _PosixNameOs())
    monkeypatch.setattr(
        handlers_sites.profiles_mod,
        "load_registry",
        lambda: {"profiles": [{"name": "p1", "region": "us-east-1"}]},
    )
    monkeypatch.setattr(handlers_sites.engine, "list_sites", lambda profile, region: [])
    outputs = json.dumps(
        [{"OutputKey": "DistributionDomainName", "OutputValue": "dbase0000000.cloudfront.net"}]
    )
    monkeypatch.setattr(handlers_sites.engine, "run_aws", lambda *a, **k: (0, outputs, ""))
    status, _payload = await handlers_sites._do_list()
    assert status == 200
    assert deployed_hosts.is_deployed_host("dbase0000000.cloudfront.net")


@pytest.mark.asyncio
async def test_a_recorded_host_that_redirects_is_not_framed(store, monkeypatch) -> None:
    """The browser would follow the redirect to a host the record never vetted."""
    _path, _heads = store
    deployed_hosts.record_deployed_urls([OWN])

    class _Redirect:
        headers = {"Location": FOREIGN}
        status = 302

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def head(self, url, allow_redirects=False, *, proxy=None):
            return _Redirect()

    monkeypatch.setattr(wp.aiohttp, "ClientSession", lambda **kw: _Session())
    assert await wp._remote_framable(OWN) is False


@pytest.mark.asyncio
async def test_backfill_keeps_a_url_only_the_second_profile_could_read(store, monkeypatch) -> None:
    """Two profiles list one distribution; the first has no URL for it."""

    class _PosixNameOs:
        name = "posix"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(deploy_handlers, "os", _PosixNameOs())
    monkeypatch.setattr(
        handlers_sites.profiles_mod,
        "load_registry",
        lambda: {
            "profiles": [{"name": "a", "region": "us-east-1"}, {"name": "b", "region": "us-east-1"}]
        },
    )
    rows = {
        "a": [{"site_id": "s", "distribution_id": "E1", "url": ""}],
        "b": [{"site_id": "s", "distribution_id": "E1", "url": OWN}],
    }
    monkeypatch.setattr(handlers_sites.engine, "list_sites", lambda profile, region: rows[profile])
    monkeypatch.setattr(handlers_sites.engine, "run_aws", lambda *a, **k: (0, "[]", ""))
    status, payload = await handlers_sites._do_list()
    assert status == 200 and len(payload["sites"]) == 1
    assert deployed_hosts.is_deployed_host("d1ownsite0000.cloudfront.net")


@pytest.mark.asyncio
async def test_base_stack_host_is_recorded_when_tag_listing_fails(store, monkeypatch) -> None:
    class _PosixNameOs:
        name = "posix"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(deploy_handlers, "os", _PosixNameOs())
    monkeypatch.setattr(
        handlers_sites.profiles_mod,
        "load_registry",
        lambda: {"profiles": [{"name": "p1", "region": "us-east-1"}]},
    )

    def _denied(profile, region):
        raise handlers_sites.engine.AWSError("tag:GetResources denied")

    monkeypatch.setattr(handlers_sites.engine, "list_sites", _denied)
    outputs = json.dumps(
        [{"OutputKey": "DistributionDomainName", "OutputValue": "dbase0000000.cloudfront.net"}]
    )
    monkeypatch.setattr(handlers_sites.engine, "run_aws", lambda *a, **k: (0, outputs, ""))
    status, payload = await handlers_sites._do_list()
    assert status == 200 and payload["profile_errors"]
    assert deployed_hosts.is_deployed_host("dbase0000000.cloudfront.net")
