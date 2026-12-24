"""What a Connection call or a Kiro call hands an app passes the app credential pass.

The pass is ``app_redaction.redacted_for_app``, the one every app seam uses. Pinned
here: a Connection tool's answer, a Connection's error text and code, and a Kiro
error's message and type all go through it; an answer the pass cannot mask is not
handed over, and error text it cannot mask is withheld.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_app_connection_calls import FakeMcp, FakeSeams, _call, approved, mcp  # noqa: F401

from kiro_crew.apps import app_redaction
from kiro_crew.apps import connection_calls as calls
from kiro_crew.apps import kiro_calls
from kiro_crew.apps.rpc_cbor import cbor_encode

#: Text only the host pass knows to mask: the scanner every route runs does not.
HELD = "host-policy-masks-this-value"


@pytest.fixture
def host_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app_redaction, "redacted_for_app", lambda text: text.replace(HELD, "[MASKED]")
    )


@pytest.mark.usefixtures("approved", "host_pass")
@pytest.mark.asyncio
async def test_a_tool_answer_passes_the_app_credential_pass(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.result = {"content": [{"type": "text", "text": f"issue body: {HELD}"}], "isError": False}
    result = await _call()
    assert result["content"][0]["text"] == "issue body: [MASKED]"


@pytest.mark.usefixtures("approved", "host_pass")
@pytest.mark.asyncio
async def test_a_connection_error_passes_the_app_credential_pass(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.error = {"code": f"E-{HELD}", "message": f"refused: {HELD}"}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    body = err.value.body()
    assert HELD not in str(body)
    assert body["upstream"]["message"] == "refused: [MASKED]"


@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
async def test_an_answer_the_pass_cannot_mask_is_not_handed_over(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def broken(_text: str) -> str:
        raise RuntimeError("no policy")

    monkeypatch.setattr(app_redaction, "redacted_for_app", broken)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "redaction_unavailable")
    assert (
        err.value.message
        == "The answer could not be checked for credentials." + calls._MAY_HAVE_RUN
    )


@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
async def test_a_credential_known_by_its_field_name_is_masked(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # The rule sees the name and the value together, as in JSON text.
    monkeypatch.setattr(
        app_redaction,
        "redacted_for_app",
        lambda text: text.replace('"SessionToken":"opaque-123"', '"SessionToken":"[MASKED]"'),
    )
    fake, _seams = mcp
    fake.result = {"content": [], "structuredContent": {"SessionToken": "opaque-123"}}
    result = await _call()
    assert result["structuredContent"] == {"SessionToken": "[MASKED]"}


@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
async def test_an_answer_the_mask_leaves_unreadable_is_not_handed_over(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(
        app_redaction, "redacted_for_app", lambda text: text.replace('"opaque-123"', "[MASKED]")
    )
    fake, _seams = mcp
    fake.result = {"content": [], "structuredContent": {"SessionToken": "opaque-123"}}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "redaction_unavailable" and "opaque-123" not in str(err.value.body())


@pytest.mark.usefixtures("host_pass")
def test_a_kiro_error_passes_the_app_credential_pass() -> None:
    body = cbor_encode({"__type": f"ns#Bad{HELD}", "message": f"denied: {HELD}"})
    with pytest.raises(kiro_calls.KiroCallError) as err:
        kiro_calls._output(kiro_calls._Reply(400, kiro_calls._PROTOCOL, body), ())
    assert HELD not in str(err.value.body()) and HELD not in err.value.message
    assert "denied: [MASKED]" in err.value.message


def test_error_text_the_pass_cannot_mask_is_withheld(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_text: str) -> Any:
        raise RuntimeError("no policy")

    monkeypatch.setattr(app_redaction, "redacted_for_app", broken)
    body = cbor_encode({"__type": "ns#Bad", "message": f"denied: {HELD}"})
    with pytest.raises(kiro_calls.KiroCallError) as err:
        kiro_calls._output(kiro_calls._Reply(400, kiro_calls._PROTOCOL, body), ())
    assert HELD not in str(err.value.body()) and HELD not in err.value.message
