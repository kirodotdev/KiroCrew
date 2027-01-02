"""persist.sh against a site the reaper has already started removing.

The in-account reaper Lambda removes an expired site over more than one pass. The
first pass switches the site off, or starts deleting its backend stack, and marks
the record ``reaping``; every later pass finishes the removal without reading
``persistent`` again. Once that mark is set persist.sh cannot keep the site, so it
must refuse instead of reporting that the reaper will skip it.

The real persist.sh (bash, against a stand-in ``aws`` command) and the real reaper
Lambda (against stand-in boto3 clients) share one fake account kept in a JSON file,
so what one writes is what the other reads. The clock is moved, never slept on.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import skill_script_helpers
from botocore.exceptions import ClientError

from kiro_crew.testing.wait import default_timeout

SCRIPTS = (
    Path(__file__).resolve().parents[1] / "src/kiro_crew/deploy/skills/artifact-deploy/scripts"
)
BASE_BUCKET = "kirocrew-deploy-base-bucket"
BASE_DIST = "ESHARED"
ACCOUNT = "123456789012"
MANIFEST = ".kirocrew-deploy.json"
START = 1_798_000_000  # a fixed instant; each reaper pass moves the clock an hour on
TTL_HOURS = 72

# The calls persist.sh makes. Anything else exits 97, so a call this file does not
# expect can never pass for a success.
AWS_STUB = r"""
import json, os, sys
path = os.environ["FAKE_AWS_STATE"]
with open(path, encoding="utf-8") as fh:
    st = json.load(fh)
a = sys.argv[1:]
while a and a[0] in ("--profile", "--region"):
    a = a[2:]
def split(url):
    bucket, _, key = url[len("s3://"):].partition("/")
    return st["buckets"][bucket]["objects"], key
if a[:2] == ["cloudformation", "describe-stacks"] and "kirocrew-deploy-base" in a:
    print(json.dumps([
        {"OutputKey": "BucketName", "OutputValue": st["base_bucket"]},
        {"OutputKey": "DistributionId", "OutputValue": st["base_dist"]},
        {"OutputKey": "DistributionDomainName", "OutputValue": "d1.example.net"},
    ]))
elif a[:2] == ["s3", "cp"] and a[3] == "-":
    objects, key = split(a[2])
    if key not in objects:
        sys.exit("fatal error: An error occurred (404) when calling the HeadObject operation")
    sys.stdout.write(objects[key])
elif a[:2] == ["s3", "cp"] and a[3].startswith("s3://"):
    objects, key = split(a[3])
    with open(a[2], encoding="utf-8") as fh:
        objects[key] = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(st, fh)
else:
    print("unexpected aws call: %r" % (a,), file=sys.stderr)
    sys.exit(97)
"""


def _err(code: str, op: str, msg: str = "") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": msg or code}}, op)


class Account:
    """One fake account: the shared bucket and distribution, site buckets, OACs, stacks."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "account.json"
        self.clock = START
        self.fail_next_disable = False
        self.save(
            {
                "base_bucket": BASE_BUCKET,
                "base_dist": BASE_DIST,
                "buckets": {BASE_BUCKET: {"objects": {}, "tags": {}}},
                "dists": {BASE_DIST: {"enabled": True, "etag": 1, "tags": {}}},
                "oacs": {},
                "stacks": {},
            }
        )
        bindir = root / "bin"
        bindir.mkdir()
        stub = bindir / "aws_stub.py"
        stub.write_text(AWS_STUB, encoding="utf-8")
        aws = bindir / "aws"
        aws.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(stub))} "$@"\n',
            encoding="utf-8",
        )
        aws.chmod(0o755)
        (root / "tmp").mkdir()

    def load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, st: dict) -> None:
        self.path.write_text(json.dumps(st), encoding="utf-8")

    def _write_manifest(self, st: dict, slug: str, **fields: object) -> None:
        made = datetime.fromtimestamp(self.clock, timezone.utc)
        record = {
            "slug": slug,
            "owner": "tester",
            "created_at": made.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires_at": (made + timedelta(hours=TTL_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "persistent": False,
            "ttl_hours": str(TTL_HOURS),
            **fields,
        }
        st["buckets"][BASE_BUCKET]["objects"][f"{slug}/{MANIFEST}"] = json.dumps(record)

    def deploy_dashboard_site(self, slug: str) -> None:
        """What a dashboard deploy leaves: its own bucket, distribution and OAC."""
        st = self.load()
        bucket, dist, oac = f"kirocrew-web-{slug}", f"E{slug.upper()}", f"O{slug.upper()}"
        st["buckets"][bucket] = {
            "objects": {f"assets/{i}.js": "x" for i in range(11)} | {"index.html": "hi"},
            "tags": {"kirocrew:site": slug},
        }
        st["dists"][dist] = {"enabled": True, "etag": 1, "tags": {"kirocrew:site": slug}}
        st["oacs"][oac] = f"deploy-web-{slug}-abc123"
        self._write_manifest(
            st, slug, arch="engine", bucket=bucket, distribution_id=dist, oac_id=oac
        )
        self.save(st)

    def deploy_app_with_backend(self, slug: str) -> None:
        """What deploy.sh plus deploy-backend.sh leave: files in the shared bucket, a stack."""
        st = self.load()
        objects = st["buckets"][BASE_BUCKET]["objects"]
        objects |= {f"{slug}/index.html": "hi", f"_backends/{slug}/code.zip": "zip"}
        st["stacks"][f"kirocrew-deploy-app-{slug}"] = {"kirocrew:site": slug}
        self._write_manifest(st, slug)
        self.save(st)

    def record(self, slug: str) -> str | None:
        return self.load()["buckets"][BASE_BUCKET]["objects"].get(f"{slug}/{MANIFEST}")

    def site(self, slug: str) -> dict:
        st = self.load()
        dist = st["dists"].get(f"E{slug.upper()}")
        bucket = st["buckets"].get(f"kirocrew-web-{slug}")
        return {
            "distribution": "gone" if dist is None else ("on" if dist["enabled"] else "off"),
            "files": None if bucket is None else len(bucket["objects"]),
        }

    def persist(self, slug: str) -> subprocess.CompletedProcess:
        """Run the real persist.sh, with the stand-in ``aws`` and this interpreter first."""
        path = os.pathsep.join(
            [str(self.root / "bin"), str(Path(sys.executable).parent), os.environ.get("PATH", "")]
        )
        env = {**os.environ, "PATH": path, "FAKE_AWS_STATE": str(self.path)}
        env |= {"PROFILE": "", "REGION": "us-east-1", "TMPDIR": str(self.root / "tmp")}
        env.pop("AWS_PROFILE", None)
        return subprocess.run(
            [shutil.which("bash") or "bash", str(SCRIPTS / "persist.sh"), slug],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )

    def reaper_pass(self) -> dict:
        """One scheduled run of the real Lambda, an hour after whatever came before."""
        import boto3

        self.clock += 3600
        clients = {"s3": _S3(self), "cloudfront": _CF(self), "cloudformation": _CFN(self)}
        env = {"BUCKET": BASE_BUCKET, "DIST_ID": BASE_DIST, "ACCOUNT_ID": ACCOUNT}
        with pytest.MonkeyPatch.context() as mp:
            for k, v in env.items():
                mp.setenv(k, v)
            mp.setattr(boto3, "client", clients.__getitem__)
            mod = skill_script_helpers.load_skill_script(
                "reaper_under_test", SCRIPTS / "reaper_lambda/index.py"
            )
            mod.time = SimpleNamespace(time=lambda: self.clock, strptime=time.strptime)
            return mod.handler({}, None)


class _S3:
    def __init__(self, acct: Account) -> None:
        self.acct = acct

    def _objects(self, st: dict, name: str, op: str) -> dict:
        if name not in st["buckets"]:
            raise _err("NoSuchBucket", op)
        return st["buckets"][name]["objects"]

    def get_paginator(self, _name: str):
        def paginate(Bucket, Prefix="", Delimiter="", ExpectedBucketOwner=ACCOUNT):
            assert ExpectedBucketOwner == ACCOUNT
            keys = self._objects(self.acct.load(), Bucket, "ListObjectsV2")
            if Delimiter:
                tops = sorted({k.split("/")[0] + "/" for k in keys if "/" in k})
                yield {"CommonPrefixes": [{"Prefix": p} for p in tops]}
            else:
                yield {"Contents": [{"Key": k} for k in keys if k.startswith(Prefix)]}

        return SimpleNamespace(paginate=paginate)

    def get_object(self, Bucket, Key):
        objects = self._objects(self.acct.load(), Bucket, "GetObject")
        if Key not in objects:
            raise _err("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(objects[Key].encode())}

    def put_object(self, Bucket, Key, Body, ContentType):
        st = self.acct.load()
        self._objects(st, Bucket, "PutObject")[Key] = Body.decode()
        self.acct.save(st)

    def get_bucket_tagging(self, Bucket, ExpectedBucketOwner):
        st = self.acct.load()
        self._objects(st, Bucket, "GetBucketTagging")
        tags = st["buckets"][Bucket]["tags"]
        return {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}

    def delete_objects(self, Bucket, Delete, ExpectedBucketOwner=ACCOUNT):
        st = self.acct.load()
        for o in Delete["Objects"]:
            self._objects(st, Bucket, "DeleteObjects").pop(o["Key"], None)
        self.acct.save(st)

    def delete_object(self, Bucket, Key):
        st = self.acct.load()
        self._objects(st, Bucket, "DeleteObject").pop(Key, None)
        self.acct.save(st)

    def delete_bucket(self, Bucket, ExpectedBucketOwner):
        st = self.acct.load()
        if self._objects(st, Bucket, "DeleteBucket"):
            raise _err("BucketNotEmpty", "DeleteBucket")
        del st["buckets"][Bucket]
        self.acct.save(st)


class _CF:
    def __init__(self, acct: Account) -> None:
        self.acct = acct

    def _dist(self, st: dict, dist_id: str, op: str) -> dict:
        if dist_id not in st["dists"]:
            raise _err("NoSuchDistribution", op)
        return st["dists"][dist_id]

    def list_tags_for_resource(self, Resource):
        d = self._dist(self.acct.load(), Resource.rsplit("/", 1)[1], "ListTagsForResource")
        return {"Tags": {"Items": [{"Key": k, "Value": v} for k, v in d["tags"].items()]}}

    def get_distribution_config(self, Id):
        d = self._dist(self.acct.load(), Id, "GetDistributionConfig")
        return {"ETag": f"v{d['etag']}", "DistributionConfig": {"Enabled": d["enabled"]}}

    def update_distribution(self, Id, IfMatch, DistributionConfig):
        if self.acct.fail_next_disable:
            self.acct.fail_next_disable = False
            raise _err("Throttling", "UpdateDistribution", "Rate exceeded")
        st = self.acct.load()
        d = self._dist(st, Id, "UpdateDistribution")
        if IfMatch != f"v{d['etag']}":
            raise _err("PreconditionFailed", "UpdateDistribution")
        d["enabled"], d["etag"] = DistributionConfig["Enabled"], d["etag"] + 1
        self.acct.save(st)

    def delete_distribution(self, Id, IfMatch):
        st = self.acct.load()
        d = self._dist(st, Id, "DeleteDistribution")
        if IfMatch != f"v{d['etag']}":
            raise _err("PreconditionFailed", "DeleteDistribution")
        if d["enabled"]:
            raise _err("DistributionNotDisabled", "DeleteDistribution")
        del st["dists"][Id]
        self.acct.save(st)

    def get_origin_access_control(self, Id):
        oacs = self.acct.load()["oacs"]
        if Id not in oacs:
            raise _err("NoSuchOriginAccessControl", "GetOriginAccessControl")
        return {
            "ETag": "o1",
            "OriginAccessControl": {"OriginAccessControlConfig": {"Name": oacs[Id]}},
        }

    def delete_origin_access_control(self, Id, IfMatch):
        st = self.acct.load()
        del st["oacs"][Id]
        self.acct.save(st)

    def create_invalidation(self, DistributionId, InvalidationBatch):
        assert DistributionId == BASE_DIST


class _CFN:
    """Backend stacks. A deleted stack is gone at once, as if CloudFormation were instant."""

    def __init__(self, acct: Account) -> None:
        self.acct = acct

    def describe_stacks(self, StackName):
        tags = self.acct.load()["stacks"].get(StackName)
        if tags is None:
            raise _err(
                "ValidationError", "DescribeStacks", f"Stack with id {StackName} does not exist"
            )
        stack = {
            "StackStatus": "CREATE_COMPLETE",
            "Tags": [{"Key": k, "Value": v} for k, v in tags.items()],
        }
        return {"Stacks": [stack]}

    def delete_stack(self, StackName):
        st = self.acct.load()
        del st["stacks"][StackName]
        self.acct.save(st)


pytestmark = [
    pytest.mark.skipif(
        os.name == "nt" or shutil.which("bash") is None, reason="persist.sh needs a POSIX bash"
    ),
    # Every persist.sh run starts bash and several interpreters; one worker runs them in turn.
    pytest.mark.xdist_group(name="persist_during_reap"),
]


@pytest.fixture
def account(tmp_path: Path) -> Account:
    return Account(tmp_path)


def _assert_refused(
    done: subprocess.CompletedProcess, before: str | None, after: str | None
) -> None:
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "is now persistent" not in done.stdout
    assert "the reaper is already removing it" in done.stderr
    assert after == before, "persist.sh rewrote a record it refused"


@pytest.mark.parametrize("switch_off_fails", [False, True], ids=["site-off", "site-still-on"])
def test_persist_refuses_a_dashboard_site_the_reaper_is_removing(
    account: Account, switch_off_fails: bool
) -> None:
    """Covers both outcomes of the first pass: it switched the site off, or it failed to."""
    account.deploy_dashboard_site("demo")
    deployed = account.site("demo")
    account.clock += TTL_HOURS * 3600
    account.fail_next_disable = switch_off_fails
    assert account.reaper_pass() == {"reaped": [], "pending": ["demo"]}
    assert account.site("demo") == {**deployed, "distribution": "on" if switch_off_fails else "off"}
    record = account.record("demo")
    assert json.loads(record or "{}").get("reaping") is True

    _assert_refused(account.persist("demo"), record, account.record("demo"))

    for _ in range(2):
        account.reaper_pass()
    assert account.site("demo") == {"distribution": "gone", "files": None}


def test_persist_refuses_an_app_whose_backend_stack_the_reaper_deleted(account: Account) -> None:
    account.deploy_app_with_backend("app")
    account.clock += TTL_HOURS * 3600
    assert account.reaper_pass() == {"reaped": [], "pending": ["app"]}
    assert account.load()["stacks"] == {}
    record = account.record("app")

    _assert_refused(account.persist("app"), record, account.record("app"))

    assert account.reaper_pass() == {"reaped": ["app"], "pending": []}


def test_persist_before_expiry_keeps_the_site(account: Account) -> None:
    account.deploy_dashboard_site("demo")
    deployed = account.site("demo")
    done = account.persist("demo")
    assert done.returncode == 0, done.stderr
    assert "'demo' is now persistent (TTL cleared; reaper will skip it)." in done.stdout
    account.clock += TTL_HOURS * 3600
    for _ in range(3):
        assert account.reaper_pass() == {"reaped": [], "pending": []}
    assert account.site("demo") == deployed
