"""What a launch that does not finish leaves behind, and what a lookup may call absent.

The stack lookup never reads an answer it cannot parse as "no stack"; a cancel asked just
before the create starts no stack; every parameter the launcher sends is one the template
has; and an uploaded source archive that cannot be deleted is named to the owner. No real
AWS call.
"""

from __future__ import annotations

import io
import json
import re
import tarfile
from typing import Any

import pytest
from test_cloud_ec2_capacity_retry import _FakeAws

import kiro_crew.cloud.source as source_mod
from kiro_crew.cloud import aws, ec2
from kiro_crew.cloud import launch_engine as le
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import sizes

TAG = "kc-22d3b9"
URI = f"s3://kirocrew-src-123456789012-us-east-1/{TAG}/kirocrew-src.tar.gz"


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> _FakeAws:
    return _FakeAws(
        monkeypatch,
        sizes.TIERS_BY_KEY["power"],
        zones=[],
        subnets={"us-east-1c": "subnet-0c", "us-east-1a": "subnet-0a"},
    )


def _deploy(fake: _FakeAws, **kw: Any) -> ec2.DeployResult:
    return ec2.deploy(
        tag=TAG,
        tier=fake.tier,
        profile="dev",
        region="us-east-1",
        ship_source=True,
        create_only=True,
        **kw,
    )


@pytest.mark.parametrize("out", ["", "not json", '{"Stacks": []}', "[]", '{"Stacks": ["x"]}'])
def test_an_unreadable_describe_stacks_answer_is_an_error_not_absent(
    monkeypatch: pytest.MonkeyPatch, out: str
) -> None:
    monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, out, ""))
    with pytest.raises(aws.AWSError, match=f"could not read stack kirocrew-{TAG}"):
        ec2.find_stack(TAG, "dev", "us-east-1")


def test_a_delete_whose_lookup_cannot_be_read_is_not_already_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(aws, "assert_human_action", lambda _a: None)
    monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, "", ""))
    with pytest.raises(aws.AWSError):
        ec2.destroy(TAG, "dev", "us-east-1", wait=False)


def test_a_cancel_asked_before_the_first_create_starts_no_stack(fake: _FakeAws) -> None:
    created: list[str] = []
    with pytest.raises(aws.AWSError, match="cancelled before its stack was created") as raised:
        _deploy(fake, cancelled=lambda: True, on_stack_id=created.append)
    assert raised.value.created_nothing is True
    assert created == [] and fake.waited == [] and fake.deployed == []
    assert fake.cleaned == 1


def test_a_failed_create_does_not_name_the_call_it_did_not_make(fake: _FakeAws) -> None:
    fake.create_answer = (
        254,
        "",
        "\nAn error occurred (ValidationError) when calling the CreateStack operation: bad\n",
    )
    with pytest.raises(aws.AWSError, match="creating the stack failed") as raised:
        _deploy(fake)
    assert "cloudformation deploy" not in str(raised.value)


def test_an_archive_a_failed_launch_cannot_delete_is_named_on_its_error(
    fake: _FakeAws, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.create_answer = (254, "", "An error occurred (ValidationError): bad")
    monkeypatch.setattr(
        source_mod,
        "delete_source",
        lambda *a, **k: {"removed": False, "uri": URI, "error": "AccessDenied"},
    )
    with pytest.raises(aws.AWSError) as raised:
        _deploy(fake)
    assert URI in raised.value.source_left and "aws s3 rm" in raised.value.source_left


@pytest.mark.parametrize(
    "answer, named",
    [
        ({"removed": True, "uri": URI, "error": ""}, False),
        ({"removed": False, "uri": URI, "error": "AccessDenied"}, True),
        (OSError("no network"), True),
    ],
)
def test_discard_source_says_only_what_it_could_not_delete(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer: Any, named: bool
) -> None:
    def _delete(*_a: Any, **_k: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(source_mod, "delete_source", _delete)
    sentence = source_mod.discard_source(TAG, "dev", "us-east-1")
    assert bool(sentence) is named
    assert ("Could not remove the uploaded source archive" in caplog.text) is named


def _job(tmp_path: Any) -> tuple[lj.LaunchJobStore, lj.LaunchJob]:
    store = lj.LaunchJobStore(tmp_path)
    job = store.create(profile="dev", region="us-east-1", size_key="light")
    job.tag = TAG
    return store, job


@pytest.mark.parametrize("confirmed", [True, False])
def test_a_confirmed_rollback_deletes_the_uploaded_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, confirmed: bool
) -> None:
    deleted: list[str] = []
    monkeypatch.setattr(ec2, "destroy", lambda *a, **k: {"destroyed": True})
    monkeypatch.setattr(ec2, "wait_for_delete", lambda *a, **k: confirmed)
    monkeypatch.setattr(
        source_mod,
        "delete_source",
        lambda tag, *a, **k: deleted.append(tag) or {"removed": False, "uri": URI, "error": "no"},
    )
    _store, job = _job(tmp_path)
    assert lj._teardown(le.RealLaunchEngine(), job) is confirmed
    assert deleted == ([TAG] if confirmed else [])
    assert (URI in job.source_left) is confirmed


def test_the_sentence_survives_a_save(tmp_path: Any) -> None:
    store, job = _job(tmp_path)
    job.source_left = f"left {URI}"
    store.save(job)
    assert store.get(job.id).source_left == f"left {URI}"


def test_every_parameter_the_launcher_sends_is_one_the_template_has() -> None:
    body = ec2._template_path().read_text(encoding="utf-8")
    block = body.split("\nParameters:\n", 1)[1]
    block = re.split(r"^[A-Za-z]", block, maxsplit=1, flags=re.MULTILINE)[0]
    declared = set(re.findall(r"^  ([A-Za-z0-9]+):\s*$", block, flags=re.MULTILINE))
    argv = ec2.build_deploy_argv(
        tag=TAG,
        tier=sizes.default_tier(),
        vpc_id="vpc-1",
        subnet_id="subnet-1",
        permissions_boundary_arn="arn:aws:iam::123456789012:policy/b",
        repo="https://example.invalid/r.git",
        ref="v1",
        allow_ssh_cidr="10.0.0.0/8",
        source_bucket="bucket",
        source_key="key",
        ami_id="ami-1",
        extra_packages="git",
        ssm_kms_key_arn="arn:aws:kms:us-east-1:123456789012:key/k",
        extra_managed_policy_arns=("arn:aws:iam::123456789012:policy/A",),
        dashboard_wheel_url="https://example.invalid/w.whl",
        dashboard_wheel_sha256="0" * 64,
        create=True,
    )
    sent = {p["ParameterKey"] for p in json.loads(argv[argv.index("--parameters") + 1])}
    assert sent <= declared, sorted(sent - declared)


def test_the_upload_leaves_out_tests_and_design_documents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(source_mod, "_staging_dir", lambda: tmp_path)
    kept = ["src/kiro_crew/a.py", "website/src/App.tsx", "docs/guides/install.md", "install.sh"]
    dropped = [
        "test/test_a.py",
        "website/src/test/a.test.tsx",
        "website/integration/a.ts",
        "docs/system-specs/modules/cloud.md",
        "docs/request-for-change/x.md",
        ".github/workflows/ci.yml",
    ]
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name in [*kept, *dropped]:
            info = tarfile.TarInfo(name)
            tar.addfile(info, io.BytesIO(b""))
    path = source_mod._refilter_archive(raw)
    try:
        with tarfile.open(path) as tar:
            assert sorted(tar.getnames()) == sorted(kept)
    finally:
        path.unlink()
