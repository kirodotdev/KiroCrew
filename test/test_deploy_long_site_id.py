"""Long artifact slugs get their own public site, and teardown finds its manifest.

Artifact slugs run to 80 characters and the site id is capped at 64, so a long
slug's site id carries a hash of the whole slug, and teardown reads the manifest
under that site id, which is where the deploy writes it.
Everything is stubbed at ``engine.run_aws``: no AWS call, no network, and every
config write lands under ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.deploy import engine, handlers
from kiro_crew.deploy import profiles as profiles_mod

_LONG_SLUG_A = "northeast-region-quarterly-revenue-and-pipeline-dashboard-for-leadership-v1"
_LONG_SLUG_B = "northeast-region-quarterly-revenue-and-pipeline-dashboard-for-leadership-v2"
_BASE_OUTPUTS = json.dumps([{"OutputKey": "BucketName", "OutputValue": "base-bucket"}])


@pytest.fixture(autouse=True)
def _isolate_config(tmp_path: Path, _floor_monkeypatch):
    """Redirect the deploy config and KIROCREW_HOME to tmp_path."""
    import kiro_crew.deploy as _deploy_pkg

    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(handlers, "config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(profiles_mod, "config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(_deploy_pkg, "config_dir", lambda: tmp_path)
    handlers._save_config("p", "us-west-2")


def _art(slug: str) -> SimpleNamespace:
    target = SimpleNamespace(profile="p", region="us-west-2", distribution_id="D1")
    return SimpleNamespace(
        slug=slug, kind="webapp", webapp_metadata=SimpleNamespace(deploy_target=target)
    )


def _fake_aws(manifest_key: str, reads: list[str], puts: list[str]):
    """A run_aws stub: the base stack, one readable manifest key, and recorded writes."""
    mine = json.dumps({"slug": "x", "distribution_id": "D1"})

    def _run_aws(argv, *a, **kw):
        if "describe-stacks" in argv:
            return (0, _BASE_OUTPUTS, "")
        if argv[:2] == ["s3", "cp"] and argv[3] == "-":
            reads.append(argv[2])
            return (0, mine, "") if argv[2] == manifest_key else (1, "", "NoSuchKey")
        puts.append(argv[3])
        return (0, "", "")

    return _run_aws


def test_long_slugs_get_distinct_site_ids():
    # The two ids are the ones deploySiteIdFor is pinned to in
    # website/src/test/PublishHub.existingLink.test.tsx.
    a = handlers._safe_site_id(_LONG_SLUG_A)
    b = handlers._safe_site_id(_LONG_SLUG_B)
    assert a == "northeast-region-quarterly-revenue-and-pipeline-das_2dcd4fc9b6bf"
    assert b == "northeast-region-quarterly-revenue-and-pipeline-das_df396bce2ebb"
    assert len(handlers._safe_site_id("x" * 80)) == handlers._SITE_ID_MAX
    assert handlers._safe_site_id(a) == a
    assert handlers._safe_site_id("launch-notes") == "launch-notes"


@pytest.mark.asyncio
async def test_teardown_expires_the_manifest_under_the_site_id(monkeypatch):
    key = f"s3://base-bucket/{handlers._safe_site_id(_LONG_SLUG_A)}/.kirocrew-deploy.json"
    reads: list[str] = []
    puts: list[str] = []
    monkeypatch.setattr(engine, "run_aws", _fake_aws(key, reads, puts))
    assert await handlers._expire_manifest_best_effort(_art(_LONG_SLUG_A)) == "expired-now"
    assert reads == [key] and puts == [key]


@pytest.mark.asyncio
async def test_teardown_falls_back_to_the_old_cut_site_id(monkeypatch):
    # A manifest under the slug cut to 64 characters is still found.
    legacy = f"s3://base-bucket/{_LONG_SLUG_A[:64]}/.kirocrew-deploy.json"
    reads: list[str] = []
    puts: list[str] = []
    monkeypatch.setattr(engine, "run_aws", _fake_aws(legacy, reads, puts))
    assert await handlers._expire_manifest_best_effort(_art(_LONG_SLUG_A)) == "expired-now"
    assert len(reads) == 2 and reads[1] == legacy
    assert puts == [legacy]


@pytest.mark.asyncio
async def test_teardown_of_a_short_slug_reads_one_key(monkeypatch):
    key = "s3://base-bucket/launch-notes/.kirocrew-deploy.json"
    reads: list[str] = []
    puts: list[str] = []
    monkeypatch.setattr(engine, "run_aws", _fake_aws(key, reads, puts))
    assert await handlers._expire_manifest_best_effort(_art("launch-notes")) == "expired-now"
    assert reads == [key] and puts == [key]


def test_no_artifact_slug_equals_a_hashed_site_id():
    # A hashed id carries "_", which the artifact slug rule refuses, so naming an
    # artifact after another artifact's site id cannot reach that site.
    from kiro_crew.artifact_store.rules import _SLUG_RE

    site_id = handlers._safe_site_id(_LONG_SLUG_A)
    assert "_" in site_id
    assert not _SLUG_RE.match(site_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("fn,verb", [("_do_recall", "recall"), ("_do_destroy", "destroy")])
async def test_recall_and_destroy_reach_a_site_tagged_with_the_cut_id(fn, verb, monkeypatch):
    # The cut id ends in "-": the long slug and the exact listed id both reach it.
    slug = "a" * 63 + "-" + "b" * 10
    cut = slug[:64]
    looked_up: list[str] = []
    acted: list[str] = []

    def _find(site_id, *a, **kw):
        looked_up.append(site_id)
        return {"distribution_id": "D1", "bucket": "b1"} if site_id == cut else None

    monkeypatch.setattr(engine, "find_site_by_tag", _find)
    monkeypatch.setattr(engine, verb, lambda site_id, *a, **kw: acted.append(site_id) or {})
    for given in (slug, cut):
        status, payload = await getattr(handlers, fn)({"site_id": given})
        assert status == 200 and payload["site_id"] == cut
        status, _ = await getattr(handlers, fn)({"site_id": given, "confirm": True})
        assert status == 200
    assert acted == [cut, cut]
    assert handlers._safe_site_id(slug) in looked_up


@pytest.mark.asyncio
async def test_recall_of_an_ordinary_id_does_one_lookup(monkeypatch):
    looked_up: list[str] = []

    def _find(site_id, *a, **kw):
        looked_up.append(site_id)
        return {"distribution_id": "D1", "bucket": "b1"}

    monkeypatch.setattr(engine, "find_site_by_tag", _find)
    status, payload = await handlers._do_recall({"site_id": "launch-notes"})
    assert status == 200 and payload["site_id"] == "launch-notes"
    assert looked_up == ["launch-notes"]


def _store_with(dist_id: str):
    target = SimpleNamespace(distribution_id=dist_id)
    art = SimpleNamespace(webapp_metadata=SimpleNamespace(deploy_target=target))
    return lambda: SimpleNamespace(get=lambda slug: art)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recorded,hashed_site,expected",
    [
        ("D1", None, "cut"),  # the artifact's own cut-id site is updated in place
        ("D9", None, "hashed"),  # another artifact's cut-id site is never reused
        ("", None, "hashed"),  # no recorded deploy: the owner cannot be told
        ("D1", {"distribution_id": "D2"}, "hashed"),  # the hashed site wins
    ],
)
async def test_deploy_reuses_a_cut_id_site_only_when_the_artifact_recorded_it(
    recorded, hashed_site, expected, monkeypatch
):
    hashed = handlers._safe_site_id(_LONG_SLUG_A)
    cut = _LONG_SLUG_A[:64]
    sites = {hashed: hashed_site, cut: {"distribution_id": "D1", "bucket": "b1"}}
    monkeypatch.setattr(engine, "find_site_by_tag", lambda site_id, *a, **kw: sites.get(site_id))
    monkeypatch.setattr(handlers, "get_default_store", _store_with(recorded))
    got = await handlers._deploy_site_id(_LONG_SLUG_A, _LONG_SLUG_A, "p", "us-west-2")
    assert got == {"cut": cut, "hashed": hashed}[expected]


@pytest.mark.asyncio
async def test_deploy_of_an_ordinary_id_does_no_lookup(monkeypatch):
    def _no_lookup(*a, **kw):
        raise AssertionError("an ordinary id needs no site lookup")

    monkeypatch.setattr(engine, "find_site_by_tag", _no_lookup)
    assert (
        await handlers._deploy_site_id("launch-notes", "launch-notes", "p", "r") == "launch-notes"
    )
