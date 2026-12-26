"""deploy-web outside us-east-1, where the tagging API never lists CloudFront distributions."""

from __future__ import annotations

import asyncio
import json
import re
from itertools import takewhile

import pytest
from deploy_web_handlers_helpers import _force_posix_shell  # noqa: F401
from deploy_web_handlers_helpers import _isolate_config  # noqa: F401

from kiro_crew.deploy import engine, handlers
from kiro_crew.deploy import profiles as profiles_mod

_DENIAL = "(AccessDeniedException): not authorized to perform: tag:GetResources (explicit deny)"
_REFUSED = (254, "", f"An error occurred {_DENIAL} in a service control policy")
_NO_SUCH = (254, "", "An error occurred (NoSuchDistribution) when calling GetDistribution")
_PERMISSION = "add `tag:GetResources in us-east-1` (policy statement `DiscoveryAndIdentity`)"
_AA, _BB = "kirocrew-web-0000000000aa", "kirocrew-web-0000000000bb"
_UNCHECKED = "CloudFront distributions in us-east-1 could not be checked"
_TWINS = f"2 distributions serve bucket {_AA}"
_FAILED = "^(tag:GetResources|CloudFront lookup) in us-east-1 failed"
_arn = "arn:aws:cloudfront::123456789012:distribution/{}".format
_url = "https://{}.cloudfront.net/".format


def _values(args: list[str], flag: str) -> list[str]:
    rest = args[args.index(flag) + 1 :] if flag in args else []
    return list(takewhile(lambda arg: not arg.startswith("--"), rest))


def _ok(payload: object) -> tuple[int, str, str]:
    return 0, json.dumps(payload), ""


class FakeAccount:
    """An account behind ``engine.run_aws``: tags list per region, ``broken`` regions fail."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.buckets: dict[str, tuple[str, dict[str, str]]] = {}  # name: (region, tags)
        self.distributions: dict[str, tuple[str, dict[str, str]]] = {}  # id: (origin, tags)
        self.gone: dict[str, tuple[str, dict[str, str]]] = {}
        self.distribution_regions = {"us-east-1"}
        self.broken: dict[str, tuple[int, str, str]] = {}

    def add_site(self, site_id: str, region: str, bucket: str, *dist_ids: str) -> None:
        tags = {engine.TAG_MANAGED: "true", engine.TAG_SITE: site_id}
        self.buckets[bucket] = (region, tags)
        origin = f"{bucket}.s3.{region}.amazonaws.com"
        self.distributions.update({dist_id: (origin, tags) for dist_id in dist_ids})

    def made(self, *verb: str) -> list[list[str]]:
        return [c for c in self.calls if tuple(c[:2]) == verb]

    def __call__(self, args, profile, timeout=30, **_kwargs):  # noqa: ANN001
        self.calls.append(args := list(args))
        verb, flag = " ".join(args[:2]), dict(zip(args, args[1:]))
        if verb == "resourcegroupstaggingapi get-resources":
            return self._get_resources(args, flag["--region"])
        if verb == "s3api create-bucket":
            self.buckets[flag["--bucket"]] = (flag["--region"], {})
        elif verb == "s3api put-bucket-tagging":
            tags = dict(re.findall(r"\{Key=([^,]+),Value=([^}]*)\}", flag["--tagging"]))
            self.buckets[flag["--bucket"]] = (self.buckets[flag["--bucket"]][0], tags)
        elif verb == "s3api get-bucket-policy":
            puts = [c[-1] for c in self.made("s3api", "put-bucket-policy") if flag["--bucket"] in c]
            return _ok({"Policy": puts[-1]}) if puts else (254, "", "(NoSuchBucketPolicy)")
        elif verb == "s3api delete-bucket":
            del self.buckets[flag["--bucket"]]
        elif verb == "cloudfront create-origin-access-control":
            return _ok({"OriginAccessControl": {"Id": "OAC1"}})
        elif verb == "cloudfront create-distribution-with-tags":
            payload = json.loads(flag["--distribution-config-with-tags"])
            dist_id = f"ENEW{len(self.distributions) + len(self.gone) + 1}"
            [origin] = payload["DistributionConfig"]["Origins"]["Items"]
            tags = {t["Key"]: t["Value"] for t in payload["Tags"]["Items"]}
            self.distributions[dist_id] = (origin["DomainName"], tags)
            dist = {"Id": dist_id, "ARN": _arn(dist_id), "DomainName": _url(dist_id)[8:-1]}
            return _ok({"Distribution": dist})
        elif verb == "cloudfront get-distribution":
            if flag["--id"] in self.gone:
                return _NO_SUCH
            origins = {"Items": [{"DomainName": self.distributions[flag["--id"]][0]}]}
            dist = {"Status": "Deployed", "DomainName": _url(flag["--id"])[8:-1]}
            return _ok({"Distribution": {**dist, "DistributionConfig": {"Origins": origins}}})
        elif verb == "cloudfront list-tags-for-resource":
            tags = self.distributions[flag["--resource"].rsplit("/", 1)[-1]][1]
            return _ok({"Tags": {"Items": [{"Key": k, "Value": v} for k, v in tags.items()]}})
        elif verb == "cloudfront get-distribution-config":
            return _ok({"ETag": "ETAG1", "DistributionConfig": {"Enabled": False}})
        elif verb == "cloudfront delete-distribution":
            del self.distributions[flag["--id"]]
        elif verb == "cloudfront list-origin-access-controls":
            return _ok({"OriginAccessControlList": {"Items": []}})
        return _ok({})

    def _get_resources(self, args: list[str], region: str) -> tuple[int, str, str]:
        if region in self.broken:
            return self.broken[region]
        wanted = [f.removeprefix("Key=").split(",Values=") for f in _values(args, "--tag-filters")]
        kinds = _values(args, "--resource-type-filters") or ["s3:bucket", "cloudfront:distribution"]
        found = [(f"arn:aws:s3:::{b}", t, "s3:bucket", r) for b, (r, t) in self.buckets.items()]
        dists = {**self.distributions, **self.gone}
        found += [(_arn(d), t, "cloudfront:distribution", "") for d, (_, t) in dists.items()]
        rows = [
            {"ResourceARN": arn, "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}
            for arn, tags, kind, home in found
            if (home == region if home else region in self.distribution_regions)
            and kind in kinds
            and all(tags.get(key) == value for key, value in wanted)
        ]
        return _ok({"ResourceTagMappingList": rows})


def _use_profiles(monkeypatch, **regions: str) -> None:
    profiles = [{"name": name, "region": region} for name, region in regions.items()]
    registry = {"version": 2, "profiles": profiles, "default": profiles[0]["name"]}
    monkeypatch.setattr(profiles_mod, "load_registry", lambda: registry)


def _regions(account: FakeAccount) -> list[str]:
    queries = account.made("resourcegroupstaggingapi", "get-resources")
    return [q[q.index("--region") + 1] for q in queries]


@pytest.fixture
def account(monkeypatch):
    fake = FakeAccount()
    monkeypatch.setattr(engine, "run_aws", fake)
    monkeypatch.setattr(engine, "_sleep", lambda _seconds: None)
    return fake


@pytest.fixture
def deploy(tmp_path):
    def run(region: str = "eu-west-1", profile: str = "p") -> dict:
        return engine.deploy("docs", str(tmp_path), profile, region)

    return run


@pytest.mark.parametrize("region", ["ap-northeast-1", "us-east-1"])
def test_a_site_is_reused_listed_recalled_and_destroyed(account, deploy, region):
    first, again = deploy(region), deploy(region)
    [entry] = engine.list_sites("p", region)
    invalidated = account.made("cloudfront", "create-invalidation")
    recalled = engine.recall("docs", "p", region)
    destroyed = engine.destroy("docs", "p", region)

    assert again["reused"] is True
    assert (again["distribution_id"], again["url"]) == (first["distribution_id"], first["url"])
    keys = ("bucket", "distribution_id", "url")
    assert [entry[k] for k in keys] == [first[k] for k in keys] and entry["status"] == "Deployed"
    assert recalled["distribution_id"] == destroyed["distribution_id"] == first["distribution_id"]
    assert len(account.made("cloudfront", "create-invalidation")) == len(invalidated) + 1
    assert account.distributions == {} and account.buckets == {}
    if region == "us-east-1":  # the one query per lookup it made before, with no type filter
        assert _regions(account) == ["us-east-1"] * 5
        assert not any("--resource-type-filters" in c for c in account.calls)


@pytest.mark.parametrize("region", ["eu-west-1", "us-east-1"])
@pytest.mark.parametrize("deleted", [False, True])
def test_a_distribution_the_tag_index_has_not_listed_yet(account, deploy, region, deleted):
    first = deploy(region)
    account.distribution_regions = set()  # the tag index lags the distribution
    if deleted:
        account.gone[first["distribution_id"]] = account.distributions.pop(first["distribution_id"])

    rebuilt, again = deploy(region), deploy(region)

    same = rebuilt["distribution_id"] == first["distribution_id"]  # only a deleted one is replaced
    assert rebuilt["bucket"] == first["bucket"] and rebuilt["reused"] is same is not deleted
    assert list(account.distributions) == [rebuilt["distribution_id"]] == [again["distribution_id"]]
    policies = [c[-1] for c in account.made("s3api", "put-bucket-policy")]
    assert len(policies) == 3 and all(_arn(again["distribution_id"]) in p for p in policies[1:])
    recalled, destroyed = engine.recall("docs", "p", region), engine.destroy("docs", "p", region)
    assert recalled["distribution_id"] == destroyed["distribution_id"] == again["distribution_id"]
    assert account.distributions == {} and account.buckets == {}


def test_a_site_with_two_distributions_refuses_a_change_and_warns_a_read(account, deploy):
    account.add_site("docs", "eu-west-1", _AA, "EFIRST", "ESECOND")

    for change in (deploy, lambda: engine.destroy("docs", "p", "eu-west-1")):
        with pytest.raises(engine.AWSError, match="ambiguous tag discovery"):
            change()
    recalled = engine.recall("docs", "p", "eu-west-1")
    [entry] = engine.list_sites("p", "eu-west-1")

    assert sorted(account.distributions) == ["EFIRST", "ESECOND"] and list(account.buckets) == [_AA]
    assert account.made("s3api", "put-bucket-policy") == account.made("s3", "sync") == []
    assert (recalled["distribution_id"], recalled["warning"]) == ("", _TWINS)
    assert account.made("s3", "rm") and not account.made("cloudfront", "create-invalidation")
    assert (entry["distribution_id"], entry["url"], entry["warning"]) == ("", "", _TWINS)


def test_a_region_pairs_only_the_sites_it_holds(account, monkeypatch):
    account.add_site("docs", "eu-west-1", _AA, "EDOCS")
    account.add_site("blog", "ap-northeast-1", _BB, "EBLOG")
    _use_profiles(monkeypatch, east="us-east-1", europe="eu-west-1", tokyo="ap-northeast-1")

    [entry] = engine.list_sites("p", "eu-west-1")
    status, payload = asyncio.run(handlers._do_list())
    assert engine.find_site_by_tag("blog", "p", "eu-west-1") is None
    with pytest.raises(engine.AWSError, match="no site found"):
        engine.destroy("blog", "p", "eu-west-1")

    assert (entry["site_id"], entry["distribution_id"]) == ("docs", "EDOCS")
    assert entry["url"] == _url("EDOCS")
    assert status == 200 and "profile_errors" not in payload
    # One row per distribution, from the profile that lists its bucket, though east comes first.
    listed = sorted((s["site_id"], s["profile"], s["bucket"], s["url"]) for s in payload["sites"])
    assert listed == [("blog", "tokyo", _BB, _url("EBLOG")), ("docs", "europe", _AA, _url("EDOCS"))]
    assert sorted(account.distributions) == ["EBLOG", "EDOCS"]
    assert sorted(account.buckets) == [_AA, _BB]


@pytest.mark.parametrize("path", ["redeploy", "unreadable", "destroy", "list", "recall"])
def test_a_refused_us_east_1_query(account, deploy, monkeypatch, path):
    account.broken["us-east-1"] = _REFUSED
    site = deploy(profile="europe")  # a first deploy needs no us-east-1 query
    assert site["reused"] is False and _regions(account) == ["eu-west-1"]
    account.add_site("blog", "eu-west-1", _BB, "EBLOG")
    _use_profiles(monkeypatch, europe="eu-west-1")
    deployed = len(account.calls)

    if path in ("redeploy", "unreadable"):  # stops, naming the call (and a refusal's permission)
        if path == "unreadable":
            account.broken["us-east-1"] = (0, "not json", "")
        with pytest.raises(engine.AWSError, match=_FAILED) as raised:
            deploy(profile="europe")
        assert (_PERMISSION in str(raised.value)) is (path == "redeploy")
    elif path == "destroy":  # stops at the preview and at the confirm
        for params in ({"site_id": "docs"}, {"site_id": "docs", "confirm": True}):
            status, payload = asyncio.run(handlers._do_destroy(params))
            assert status == 502 and _PERMISSION in payload["error"]
            assert payload["missing_statement"] == "DiscoveryAndIdentity"
    elif path == "list":  # goes on: the region's sites, with one warning for the profile
        status, payload = asyncio.run(handlers._do_list())
        listed = [(s["site_id"], s["bucket"], s["url"], "warning" in s) for s in payload["sites"]]
        assert status == 200
        assert listed == [("blog", _BB, "", False), ("docs", site["bucket"], "", False)]
        [warning] = payload["profile_errors"]
        assert warning.startswith(f"europe: {_UNCHECKED}") and _PERMISSION in warning
    else:  # goes on: the bucket is emptied, and the distribution is left with a warning
        confirm = {"site_id": "docs", "confirm": True, "expected_bucket": site["bucket"]}
        _, preview = asyncio.run(handlers._do_recall({"site_id": "docs"}))
        status, recalled = asyncio.run(handlers._do_recall(confirm))
        assert preview["resources"]["bucket"] == site["bucket"]
        assert _PERMISSION in preview["warning"]
        assert status == 200 and recalled["recalled"] is True and _PERMISSION in recalled["warning"]

    acted = [c[:3] for c in account.calls[deployed:] if c[0] != "resourcegroupstaggingapi"]
    assert acted == ([["s3", "rm", f"s3://{site['bucket']}"]] if path == "recall" else [])
    assert sorted(account.distributions) == sorted(["EBLOG", site["distribution_id"]])
    assert site["bucket"] in account.buckets and len(account.made("s3", "sync")) == 1
