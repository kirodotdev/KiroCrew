"""The message-body credential refusal holds inside an output seam with redaction off.

The tool approval of a chat turn runs inside that turn's CHAT seam, and a replayed
prompt inside ACP_PROMPT. With the owner's redaction setting off (the default), a
credential pass inside such a seam returns its input unchanged, so a gate that
compares ``redact(x)`` with ``x`` must run its pass in full or it reads every body
as clean.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from denied_builtins_on import manager_with_builtins_on

import kiro_crew.sel as sel_mod
from kiro_crew import redaction_seams
from kiro_crew.llm_helpers import (
    _MAX_SCANNABLE_TOOL_INPUT_CHARS,
    ToolApprovalPolicy,
    _resolve_permission,
)
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.security import mcp_body_fields as mbf
from kiro_crew.security.redaction import redact_credentials
from kiro_crew.testing.synthetic_credentials import github_classic

_SERVER = "gmail"
_TOOL = "send_email"
_HTML_ROW = '<tr><td style="padding:4px">Quarterly item</td><td>Status: on track</td></tr>\n'
_TOKEN = github_classic(seed=611)
#: The size the finding measured: just over the 20 KiB command-scan limit.
_OVER = 20_659


def _html(size: int) -> str:
    return (_HTML_ROW * (size // len(_HTML_ROW) + 1))[:size]


def _over_limit_body_with_token() -> str:
    tail = f"<p>token: {_TOKEN}</p>"
    body = _html(_OVER - len(tail)) + tail
    assert len(body) == _OVER > _MAX_SCANNABLE_TOOL_INPUT_CHARS
    return body


def _tracking_mail(size: int) -> str:
    link = (
        '<a href="https://click.example-mail.com/ls/click?upn=u001.'
        + "&amp;".join(
            f"utm_{k}=quarterly-update-newsletter-{k}-2026"
            for k in ("source", "medium", "campaign", "content", "term", "id")
        )
        + '">read</a>\n'
    )
    return (link * (size // len(link) + 1))[:size]


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(mbf, "store_path", lambda: tmp_path / "mcp_body_fields.json")
    with mbf._REFUSALS_LOCK:
        mbf._REFUSALS.clear()
    yield
    with mbf._REFUSALS_LOCK:
        mbf._REFUSALS.clear()


@pytest.fixture
def redaction_off() -> Iterator[None]:
    """The owner's setting published off for one test, and back to the default after."""
    redaction_seams.publish(True)
    try:
        yield
    finally:
        redaction_seams.publish(False)


class _Provider:
    async def approve_tool(self, request_id: str) -> None:
        pass

    async def reject_tool(self, request_id: str) -> None:
        pass


def _event(body: str) -> LLMEvent:
    params = {"to": "team@example.com", "subject": "Weekly report", "body": body}
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"@{_SERVER}/{_TOOL}",
        request_id="r1",
        tool_kind="other",
        tool_input=json.dumps(params),
        raw_tool_params=params,
        raw_params_trusted=True,
        shell_classified=True,
        is_shell=False,
        mcp_identity_trusted=True,
        mcp_server_name=_SERVER,
        tool_name=_TOOL,
    )


async def _approved_in(seam: str, body: str) -> bool:
    with (
        patch.object(sel_mod.SecurityEventLog, "_instance", MagicMock()),
        redaction_seams.output_seam(seam),
    ):
        return await _resolve_permission(
            _Provider(),  # type: ignore[arg-type]
            _event(body),
            ToolApprovalPolicy.AUTO_APPROVE,
            manager_with_builtins_on(),
        )


def _refusal_in(seam: str, body: str) -> str | None:
    with redaction_seams.output_seam(seam):
        return mbf.body_field_match_refusal(
            {"body": body}, _SERVER, _TOOL, _MAX_SCANNABLE_TOOL_INPUT_CHARS
        )


_OWNER_SEAMS = (redaction_seams.CHAT, redaction_seams.ACP_PROMPT)


class TestARefusalHoldsInsideAnOwnerSeam:
    @pytest.mark.parametrize("seam", _OWNER_SEAMS)
    def test_an_over_limit_body_with_a_token_is_refused(self, redaction_off, seam) -> None:
        refusal = _refusal_in(seam, _over_limit_body_with_token())
        assert refusal is not None
        assert "matched the credential check" in refusal
        assert _TOKEN not in refusal

    @pytest.mark.parametrize("seam", _OWNER_SEAMS)
    @pytest.mark.asyncio
    async def test_the_approval_refuses_the_send(self, redaction_off, seam) -> None:
        assert await _approved_in(seam, _over_limit_body_with_token()) is False

    def test_the_channels_seam_still_refuses(self, redaction_off) -> None:
        assert _refusal_in(redaction_seams.CHANNELS, _over_limit_body_with_token()) is not None

    def test_with_the_setting_on_the_refusal_is_unchanged(self) -> None:
        assert _refusal_in(redaction_seams.CHAT, _over_limit_body_with_token()) is not None


class TestLegitimateUseIsUnchanged:
    @pytest.mark.parametrize("seam", _OWNER_SEAMS)
    @pytest.mark.asyncio
    async def test_a_body_under_the_limit_with_a_token_is_sent(self, redaction_off, seam) -> None:
        assert await _approved_in(seam, f"<p>token: {_TOKEN}</p>") is True

    @pytest.mark.parametrize("seam", _OWNER_SEAMS)
    @pytest.mark.asyncio
    async def test_an_over_limit_tracking_mail_with_no_credential_is_sent(
        self, redaction_off, seam
    ) -> None:
        body = _tracking_mail(_OVER + 4096)
        assert await _approved_in(seam, body) is True

    @pytest.mark.parametrize("seam", _OWNER_SEAMS)
    def test_an_over_limit_plain_report_is_not_refused(self, redaction_off, seam) -> None:
        assert _refusal_in(seam, _html(_OVER + 4096)) is None

    @pytest.mark.parametrize("seam", _OWNER_SEAMS)
    def test_the_owner_still_reads_text_unmasked_after_the_gate(self, redaction_off, seam) -> None:
        text = f"my token is {_TOKEN}"
        with redaction_seams.output_seam(seam):
            assert (
                mbf.body_field_match_refusal(
                    {"body": _over_limit_body_with_token()},
                    _SERVER,
                    _TOOL,
                    _MAX_SCANNABLE_TOOL_INPUT_CHARS,
                )
                is not None
            )
            assert redact_credentials(text)[0] == text

    def test_outside_a_seam_text_is_still_masked(self, redaction_off) -> None:
        assert _TOKEN not in redact_credentials(f"my token is {_TOKEN}")[0]
