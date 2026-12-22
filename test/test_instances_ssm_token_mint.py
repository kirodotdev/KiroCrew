"""The SSM mint and runner turn every dispatch failure into their own error shape."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.cloud.aws import AWSError
from kiro_crew.cloud.ssm import CommandResult
from kiro_crew.cloud.ssm_handout import Handout
from kiro_crew.instances import ssm_token_mint as sm
from kiro_crew.instances.validation import SsmValidationError

_TARGET = "i-0123456789abcdef0"


def _send_raising(exc: BaseException):
    async def _send(*_a, **_k):
        raise exc

    return _send


class TestSsmMint:
    @pytest.mark.asyncio
    async def test_a_successful_run_returns_the_token_from_its_url(self, monkeypatch):
        sent = []

        async def _send(
            target, remote_command, profile, region, run_as, timeout_secs, launchers, marker_port
        ):
            sent.append((target, profile, region, run_as, timeout_secs))
            result = CommandResult(
                status="Success",
                stdout="http://localhost:7777?token=eyJa.b\n",
                stderr="",
                exit_code=0,
            )
            return Handout("eyJa.b", result, True)

        monkeypatch.setattr(sm, "_handout_over_ssm", _send)
        token = await sm.mint_remote_token_ssm(
            f"  {_TARGET}  ", aws_region="us-west-2", ssm_run_as="ubuntu"
        )
        assert token == "eyJa.b"
        assert sent == [(_TARGET, "", "us-west-2", "ubuntu", sm._DEFAULT_MINT_TIMEOUT_SECS)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc, expected",
        [
            (SsmValidationError("bad run_as"), f"invalid SSM settings for {_TARGET}: bad run_as"),
            (AWSError("AccessDenied"), f"SSM send-command failed for {_TARGET}: AccessDenied"),
        ],
    )
    async def test_a_dispatch_failure_becomes_a_token_mint_error(self, monkeypatch, exc, expected):
        monkeypatch.setattr(sm, "_handout_over_ssm", _send_raising(exc))
        with pytest.raises(sm.TokenMintError) as excinfo:
            await sm.mint_remote_token_ssm(_TARGET)
        assert str(excinfo.value) == expected
        assert excinfo.value.__cause__ is exc

    @pytest.mark.asyncio
    async def test_a_successful_run_without_a_token_says_so(self, monkeypatch):
        async def _send(*_a, **_k):
            result = CommandResult(status="Success", stdout="no url here\n", stderr="", exit_code=0)
            return Handout("", result, False)

        monkeypatch.setattr(sm, "_handout_over_ssm", _send)
        with pytest.raises(sm.TokenMintError) as excinfo:
            await sm.mint_remote_token_ssm(_TARGET)
        assert str(excinfo.value) == (
            f"could not parse a token from {_TARGET} output over SSM (stderr: <none>)"
        )


class TestSsmRunnerFailures:
    def test_bad_settings_return_minus_one_without_dispatching(self, monkeypatch):
        monkeypatch.setattr(sm, "_send_over_ssm", _send_raising(AssertionError("dispatched")))
        rc, msg = asyncio.run(sm.run_remote_kirocrew_ssm("x-0123456789abcdef0", "restart"))
        assert rc == -1
        assert msg.startswith("invalid SSM settings: ")

    @pytest.mark.parametrize(
        "exc, expected",
        [
            (asyncio.TimeoutError(), "timed out after 90.0s"),
            (AWSError("AccessDenied"), "SSM send-command failed: AccessDenied"),
        ],
    )
    def test_a_dispatch_failure_returns_minus_one(self, monkeypatch, exc, expected):
        monkeypatch.setattr(sm, "_send_over_ssm", _send_raising(exc))
        rc, msg = asyncio.run(sm.run_remote_kirocrew_ssm(_TARGET, "restart"))
        assert (rc, msg) == (-1, expected)
