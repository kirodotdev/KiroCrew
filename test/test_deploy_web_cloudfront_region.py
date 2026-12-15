"""deploy-web outside us-east-1, where the tagging API never lists CloudFront distributions.

Every AWS call goes to :class:`FakeAccount` through ``engine.run_aws``; no test reaches AWS.
"""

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
    """One AWS account behind ``engine.run_aws``, answering as the real services do.

    ``get-resources`` lists what is tagged in its region, filters ANDed: a bucket in its own
    region, a distribution in ``distribution_regions``, a ``gone`` one too (a deletion it has
    not caught up with). A region in ``broken`` answers with its reply, such as a denial.
    """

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
        elif verb == "s3api delete-bucket":
            del self.buckets[flag["--bucket"]]
        elif verb == "cloudfront create-origin-access-control":
            return _ok({"OriginAccessControl": {"Id": "OAC1"}})
        elif verb == "cloudfront create-distribution-with-tags":
            payload = json.loads(flag["--distribution-config-with-tags"])
            dist_id = f"ENEW{len(self.distributions) + 1}"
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


def test_outside_us_east_1_a_site_is_reused_recalled_and_destroyed(account, deploy):
    first, again = deploy(), deploy()
    kept = list(account.distributions)
    invalidated = account.made("cloudfront", "create-invalidation")
    recalled = engine.recall("docs", "p", "eu-west-1")
    destroyed = engine.destroy("docs", "p", "eu-west-1")

    assert again["reused"] is True
    assert (again["distribution_id"], again["url"]) == (first["distribution_id"], first["url"])
    assert kept == [first["distribution_id"]]
    # Every bucket policy names the first distribution, so its URL keeps serving.
    puts = account.made("s3api", "put-bucket-policy")
    policies = [json.loads(c[c.index("--policy") + 1]) for c in puts]
    pinned = {p["Statement"][0]["Condition"]["StringEquals"]["AWS:SourceArn"] for p in policies}
    assert pinned == {_arn(first["distribution_id"])}
    assert recalled["distribution_id"] == destroyed["distribution_id"] == first["distribution_id"]
    assert len(account.made("cloudfront", "create-invalidation")) == len(invalidated) + 1
    assert account.distributions == {} and account.buckets == {}


@pytest.mark.parametrize("region", ["ap-northeast-1", "us-east-1"])
def test_the_listing_shows_the_url_and_state(account, deploy, region):
    site, again = deploy(region), deploy(region)

    [entry] = engine.list_sites("p", region)

    assert again["reused"] is True and again["distribution_id"] == site["distribution_id"]
    assert (entry["bucket"], entry["distribution_id"]) == (site["bucket"], site["distribution_id"])
    assert (entry["url"], entry["status"]) == (site["url"], "Deployed")
    if region == "us-east-1":  # the one query per lookup it made before, with no type filter
        assert _regions(account) == ["us-east-1"] * 3
        assert not any("--resource-type-filters" in c for c in account.calls)


def test_a_distribution_the_regional_query_lists_needs_no_second_query(account):
    account.add_site("docs", "eu-west-1", _AA, "EDOCS")
    account.distribution_regions = {"us-east-1", "eu-west-1"}

    site = {"bucket": _AA, "distribution_id": "EDOCS", "distribution_arn": _arn("EDOCS")}
    assert engine.find_site_by_tag("docs", "p", "eu-west-1") == site
    assert [entry["url"] for entry in engine.list_sites("p", "eu-west-1")] == [_url("EDOCS")]
    assert _regions(account) == ["eu-west-1"] * 2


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


def test_a_site_whose_distribution_was_deleted_gets_exactly_one_new_one(account, deploy):
    account.add_site("docs", "eu-west-1", _AA, "EGONE")
    account.gone["EGONE"] = account.distributions.pop("EGONE")  # the tagging API still lists it

    rebuilt, again = deploy(), deploy()

    assert rebuilt["bucket"] == _AA
    assert again["reused"] is True and again["distribution_id"] == rebuilt["distribution_id"]
    assert list(account.distributions) == [rebuilt["distribution_id"]]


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
    listed = sorted((s["site_id"], s["profile"], s["url"], s["status"]) for s in payload["sites"])
    assert listed == [
        ("blog", "east", _url("EBLOG"), "Deployed"),
        ("blog", "tokyo", _url("EBLOG"), "Deployed"),
        ("docs", "east", _url("EDOCS"), "Deployed"),
        ("docs", "europe", _url("EDOCS"), "Deployed"),
    ]
    assert sorted(account.distributions) == ["EBLOG", "EDOCS"]
    assert sorted(account.buckets) == [_AA, _BB]


def test_a_site_id_in_two_regions_pairs_each_bucket_with_its_own_distribution(account, deploy):
    account.add_site("docs", "eu-west-1", _AA, "EDOCS")
    # A deploy in ap-northeast-1 stopped before it made the site's distribution there.
    account.add_site("docs", "ap-northeast-1", _BB)

    tokyo, europe, again = deploy("ap-northeast-1"), deploy(), deploy("ap-northeast-1")
    engine.destroy("docs", "p", "ap-northeast-1")

    assert tokyo["bucket"] == _BB and tokyo["distribution_id"] not in ("", "EDOCS")
    assert again["reused"] is True and again["distribution_id"] == tokyo["distribution_id"]
    assert europe["reused"] is True and europe["distribution_id"] == "EDOCS"
    assert (list(account.distributions), list(account.buckets)) == (["EDOCS"], [_AA])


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
