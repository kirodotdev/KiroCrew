"""``cloud/ssm_hybrid.py``: the hybrid-activation calls two lanes share.

Each call is driven through a recording ``call`` so the argv the AWS CLI would get is
pinned: one tag per argument, a one-registration activation, filters on the activation
id, and best-effort deletes that log instead of raising. The activation code never reaches
an argument list or a log line.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from kiro_crew.cloud import ssm_hybrid
from kiro_crew.cloud.aws import AWSError


class _Calls:
    def __init__(self, answers: list[Any] | None = None, *, fail: bool = False) -> None:
        self.argv: list[list[str]] = []
        self.actions: list[str] = []
        self.answers = list(answers or [])
        self.fail = fail

    def __call__(self, args: list[str], profile: str, region: str, **kw: Any) -> Any:
        self.argv.append(list(args))
        self.actions.append(kw["action"])
        if self.fail:
            raise AWSError("AccessDenied", action=kw["action"])
        return self.answers.pop(0) if self.answers else {}


def test_an_activation_registers_one_node_and_carries_both_tags() -> None:
    calls = _Calls([{"ActivationId": "a-1", "ActivationCode": "code-xyz"}])
    got = ssm_hybrid.create_activation(
        role="arn:aws:iam::000000000000:role/path/node-role",
        instance_name="kc-abc",
        tag="kc-abc",
        expiry_minutes=60,
        profile="p",
        region="us-east-1",
        call=calls,
    )
    assert got == ssm_hybrid.Activation("a-1", "code-xyz")
    argv = calls.argv[0]
    assert argv[:2] == ["ssm", "create-activation"]
    assert argv[argv.index("--iam-role") + 1] == "node-role"
    assert argv[argv.index("--registration-limit") + 1] == "1"
    tags = argv[argv.index("--tags") + 1 : argv.index("--tags") + 3]
    assert tags == ["Key=kirocrew:managed,Value=true", "Key=kirocrew:launch,Value=kc-abc"]
    assert calls.actions == ["ssm:CreateActivation"]


def test_an_answer_without_an_id_is_an_error() -> None:
    with pytest.raises(AWSError, match="no ActivationId"):
        ssm_hybrid.create_activation(
            role="r",
            instance_name="n",
            tag="t",
            expiry_minutes=60,
            profile="",
            region="",
            call=_Calls([{}]),
        )


def test_online_nodes_filters_on_the_activation_and_keeps_online_rows_only() -> None:
    calls = _Calls(
        [
            {
                "InstanceInformationList": [
                    {"InstanceId": "mi-1", "PingStatus": "Online"},
                    {"InstanceId": "mi-2", "PingStatus": "ConnectionLost"},
                ]
            }
        ]
    )
    rows = ssm_hybrid.online_nodes(
        "a-1",
        profile="p",
        region="r",
        filters=("Key=tag:kirocrew:launch,Values=kc-abc",),
        call=calls,
    )
    assert [r["InstanceId"] for r in rows] == ["mi-1"]
    assert calls.argv[0][3:5] == [
        "Key=ActivationIds,Values=a-1",
        "Key=tag:kirocrew:launch,Values=kc-abc",
    ]


def test_describe_activation_reads_the_registration_count() -> None:
    calls = _Calls([{"ActivationList": [{"ActivationId": "a-1", "RegistrationsCount": 1}]}])
    entry = ssm_hybrid.describe_activation("a-1", call=calls)
    assert entry == {"ActivationId": "a-1", "RegistrationsCount": 1}
    assert "FilterKey=ActivationIds,FilterValues=a-1" in calls.argv[0]
    assert ssm_hybrid.describe_activation("a-1", call=_Calls([{"ActivationList": []}])) is None


def test_deletes_are_best_effort_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.ERROR, logger="kiro_crew.cloud.ssm_hybrid")
    assert ssm_hybrid.delete_activation("a-1", profile="", region="", call=_Calls()) is True
    assert not ssm_hybrid.delete_activation("a-1", profile="", region="", call=_Calls(fail=True))
    assert not ssm_hybrid.deregister_node("mi-1", profile="", region="", call=_Calls(fail=True))
    text = caplog.text
    assert "a-1 was not deleted" in text and "mi-1 was not deregistered" in text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("node-role", "node-role"),
        ("arn:aws:iam::000000000000:role/node-role", "node-role"),
        ("arn:aws:iam::000000000000:role/a/b/node-role", "node-role"),
    ],
)
def test_role_name_takes_a_name_or_an_arn(value: str, expected: str) -> None:
    assert ssm_hybrid.role_name(value) == expected


def test_the_default_call_is_read_when_the_call_is_made(monkeypatch) -> None:
    """A patch of ``aws.checked_json`` reaches a call made with no ``call``."""
    calls = _Calls()
    monkeypatch.setattr("kiro_crew.cloud.aws.checked_json", calls)
    ssm_hybrid.delete_activation("a-9", profile="", region="")
    assert calls.argv == [["ssm", "delete-activation", "--activation-id", "a-9"]]
