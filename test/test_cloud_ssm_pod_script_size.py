"""Every pod verb's Run Command on a launched host must fit SSM's size limit."""

from __future__ import annotations

import base64
import gzip
import json

import pytest

from kiro_crew.cloud import aws
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import ssm

#: SSM's limit on a ``send-command``'s parameters and document together, as its
#: ``MaxDocumentSizeExceeded`` error states it, less room for the
#: ``AWS-RunShellScript`` document.
SSM_PARAMETERS_MAX = 97 * 1024 - 2048

_HEX = "a" * 64
_COMMIT = "b" * 40
_CLAIMS = ",".join([_COMMIT] * 8)

#: The longest arguments of each verb a launched host runs.
LONGEST = {
    "start": (
        "n" * 40,
        _COMMIT,
        "bundle",
        "9" * 9,
        "9" * 9,
        _HEX,
        "sha256:" + _HEX,
        _CLAIMS,
        "main",
        _CLAIMS,
        "-",
    ),
    "status": ("n" * 40,),
    "restart": ("n" * 40,),
    "down": ("n" * 40,),
    "logs": ("n" * 40, "9" * 9),
    "api": ("n" * 40, "HEAD", "/api" + "a" * 1000),
    "url": ("n" * 40,),
    "handout": ("n" * 40, "9" * 9, _HEX),
    "answer": ("n" * 40, "9" * 9, _HEX, "status"),
    "probe": (hps.REPO_URL,),
}


def _launched_script(verb: str) -> str:
    return hps.script(verb, *LONGEST[verb], owner="o" * 64, sent=1_700_000_000_000)


def test_every_launched_host_verb_is_measured() -> None:
    assert set(LONGEST) == set(hps.VERBS) - set(hps.KEY_VERBS)


@pytest.mark.parametrize("verb", sorted(LONGEST))
def test_a_pod_verb_is_sent_within_the_ssm_limit(verb: str, monkeypatch) -> None:
    sent: list[str] = []

    def checked_json(argv, *_args, **_kwargs):
        param = argv[argv.index("--parameters") + 1]
        sent.append(param)
        return {"Command": {"CommandId": "c-1"}}

    reply = json.dumps({"Status": "Success", "ResponseCode": 0})
    monkeypatch.setattr(ssm, "SHORT_COMMAND_LINE", False)
    monkeypatch.setattr(aws, "checked_json", checked_json)
    monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, reply, ""))

    ssm.run_command("i-0abc", _launched_script(verb))

    assert len(sent[0].encode()) <= SSM_PARAMETERS_MAX


def test_a_long_script_reaches_the_host_shell_unchanged() -> None:
    script = _launched_script("status")

    echo, payload, *rest = ssm._wrap_remote_command(script, "ec2-user").split(" ")

    assert (echo, " ".join(rest)) == ("echo", "| base64 -d | gunzip | sudo -u ec2-user -i bash")
    assert gzip.decompress(base64.b64decode(payload)).decode() == script
