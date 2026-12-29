"""A Connection call whose answer or error echoes a token the call sent is refused whole.

The answer is never handed over changed: 502 ``credential_in_answer``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_app_connection_calls import (  # noqa: F401
    APP,
    ARGS,
    GRANT_A,
    RENEWED,
    SLUG,
    TOKEN,
    TOOL,
    FakeMcp,
    FakeSeams,
    _call,
    _no_token,
    approved,
    mcp,
)

from kiro_crew.apps import connection_calls as calls


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_token_the_vendor_echoes_in_a_tools_own_error_refuses_the_answer(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.result = {"content": [{"type": "text", "text": f"bad key {TOKEN}"}], "isError": True}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    _no_token(err.value.body(), str(err.value))
    assert (err.value.status, err.value.code) == (502, "credential_in_answer")
    assert "[REDACTED]" not in json.dumps(err.value.body())


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    "where",
    [
        {"a": {"b": [1, None, True, f"x{TOKEN}y"]}},
        {"a": {"b": [{TOKEN: 1}]}},
        # A key equal to the mask beside the token key: a rewrite would drop one entry.
        {"[REDACTED]": "kept", TOKEN: "lost"},
    ],
    ids=["in-a-string", "as-a-key", "beside-a-mask-key"],
)
async def test_a_token_the_vendor_echoes_deep_in_structured_content_refuses_the_answer(
    mcp: tuple[FakeMcp, FakeSeams], where: dict[str, Any]  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.result = {"content": [], "structuredContent": where}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    _no_token(err.value.body(), str(err.value))
    assert (err.value.status, err.value.code) == (502, "credential_in_answer")
    assert err.value.message.endswith(calls._MAY_HAVE_RUN)


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    "error",
    [{"code": -1, "message": f"echo {TOKEN} back"}, {"code": f"E{TOKEN}", "message": "no"}],
    ids=["message", "code"],
)
async def test_a_token_the_vendor_echoes_in_a_json_rpc_error_refuses_the_answer(
    mcp: tuple[FakeMcp, FakeSeams], error: dict[str, Any]  # noqa: F811
) -> None:
    fake, _seams = mcp
    # No "Bearer" before it: only the exact value this call sent can be matched.
    fake.error = error
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    _no_token(err.value.body(), str(err.value))
    assert (err.value.status, err.value.code) == (502, "credential_in_answer")


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_renewed_token_and_the_first_one_both_refuse_the_answer(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
) -> None:
    fake, seams = mcp
    fake.unauthorized = 1
    # The renewed token alone: the first one is checked by the error below.
    fake.result = {"content": [], "structuredContent": {"new": RENEWED}}
    with pytest.raises(calls.ConnectionCallError) as first:
        await _call()
    assert seams.tokens == [False, True]
    _no_token(first.value.body(), str(first.value))
    assert first.value.code == "credential_in_answer"

    # An error raised after the first token went out that echoes it is refused whole too.
    async def renewal_echoes(_slug: str, refused: str | None) -> tuple[str, str, str]:
        if refused is not None:
            raise calls.ConnectionCallError(
                409, "connection_sign_in_required", f"no {TOKEN}", upstream={"m": [TOKEN]}
            )
        return TOKEN, GRANT_A, "rev-0"

    seams_ = calls.Seams(
        endpoint=seams.endpoint,
        sign_in_state=seams.sign_in_state,
        access_token=renewal_echoes,
        governance_denial=seams.governance_denial,
    )
    fake.unauthorized = 1
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls.call_connection_tool(APP, SLUG, TOOL, dict(ARGS), caller="hook", seams=seams_)
    _no_token(err.value.body(), str(err.value))
    assert (err.value.status, err.value.code, err.value.upstream) == (
        502,
        "credential_in_answer",
        None,
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    "error",
    # The first token, cut inside it by the 300-character limit or the 64-character type.
    [{"code": -1, "message": "x" * 290 + TOKEN}, {"code": "E" * 40 + TOKEN, "message": "no"}],
    ids=["message-cut", "code-cut"],
)
async def test_the_first_token_in_a_vendor_error_after_a_renewal_refuses_the_answer(
    mcp: tuple[FakeMcp, FakeSeams], error: dict[str, Any]  # noqa: F811
) -> None:
    fake, seams = mcp
    fake.unauthorized = 1
    fake.error = error
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert seams.tokens == [False, True]
    body = json.dumps(err.value.body())
    assert TOKEN[:16] not in body and RENEWED[:16] not in body
    assert (err.value.status, err.value.code) == (502, "credential_in_answer")
    assert err.value.message.endswith(calls._MAY_HAVE_RUN)
