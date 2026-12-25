"""The gateway's sandboxed ``aws`` children get no gateway-owned credentials.

``load_credentials`` seeds the channel, source-control and governance credentials
into the gateway's environment for the children that need them. At the default
``standard`` tier the OS launcher keeps those names, so each sandboxed ``aws``
spawn site drops them itself: ``cloud.aws.run_aws``, the deploy engine's
``run_aws`` and Polly synthesis. The AWS settings and ``HOME`` still reach the
child.

Each test sets four placeholder credentials in the gateway's environment, as
``load_credentials`` leaves them, and reads the ``env=`` the site hands its spawn,
with the sandbox wrap stubbed to identity and the AWS CLI lookup stubbed to the
bare name.
"""

from __future__ import annotations

import os
import subprocess

import pytest
from voice_reply_helpers import _no_argv_prefixers  # noqa: F401
from voice_reply_helpers import _polly_consented_fixture  # noqa: F401
from voice_reply_helpers import _mock_subprocess

from kiro_crew.cloud import aws
from kiro_crew.deploy import engine
from kiro_crew.voice_reply import _synthesize_polly

_FAKE_DOTENV = {
    "SLACK_BOT_TOKEN": "xoxb-FAKE",
    "TELEGRAM_BOT_TOKEN": "FAKE",
    "JIRA_API_TOKEN": "FAKE",
    "KIROCREW_POLICY_HEADERS": "FAKE",
}


@pytest.fixture
def _seeded(tmp_path, monkeypatch):
    """The gateway's environment holding four placeholder credentials."""
    for k, v in _FAKE_DOTENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("AWS_PROFILE", "kc-test")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _assert_child_env(env: dict[str, str]) -> None:
    assert sorted(set(_FAKE_DOTENV) & set(env)) == []
    assert env["AWS_PROFILE"] == "kc-test"
    assert env["HOME"] == os.environ["HOME"]


class _DoneProc:
    returncode = 0

    def communicate(self, timeout=None):  # noqa: ANN001
        return "", ""


def test_cloud_run_aws_hands_its_child_no_gateway_credential(_seeded, monkeypatch):
    seen: dict = {}

    def fake_popen(argv, **kwargs):  # noqa: ANN001
        seen["env"] = kwargs["env"]
        return _DoneProc()

    monkeypatch.setattr(aws, "resolve_aws_bin", lambda: "aws")
    monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode, **kw: (list(argv), None))
    monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(aws, "popen_limited", fake_popen)

    assert aws.run_aws(["sts", "get-caller-identity"]) == (0, "", "")
    _assert_child_env(seen["env"])


def test_deploy_engine_run_aws_hands_its_child_no_gateway_credential(_seeded, monkeypatch):
    seen: dict = {}

    def fake_run_limited(argv, **kwargs):  # noqa: ANN001
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(engine, "resolve_aws_bin", lambda: "aws")
    monkeypatch.setattr(engine, "wrap_argv", lambda argv, **kw: (list(argv), None))
    monkeypatch.setattr(engine, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(engine, "run_limited", fake_run_limited)

    assert engine.run_aws(["sts", "get-caller-identity"], "kc-test")[0] == 0
    _assert_child_env(seen["env"])


@pytest.mark.asyncio
async def test_polly_synthesis_hands_its_child_no_gateway_credential(
    _seeded, _polly_consented, monkeypatch
):
    seen: dict = {}

    async def fake_exec(*cmd, **kwargs):  # noqa: ANN002, ANN003
        seen["env"] = kwargs["env"]
        with open(cmd[-1], "wb") as f:
            f.write(b"x" * 200)
        return _mock_subprocess()

    monkeypatch.setattr("kiro_crew.voice_reply.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.voice_reply.resolve_polly_cli", lambda: "aws")
    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)

    result = await _synthesize_polly("<speak>hi</speak>")
    assert result is not None
    os.unlink(result)
    _assert_child_env(seen["env"])
