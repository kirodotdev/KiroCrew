"""A Connection tool's answer is checked for credentials, never rewritten.

``app_redaction.checked_answer_for_app`` runs the app credential pass over each string
and over the answer as JSON text, only to look. An answer it would change is refused
whole (502 ``credential_in_answer``); any other answer reaches the app byte-identical.
The one exception is the signature of a signed download link (S3, GCS, Azure), which is
what the approved tool was asked to return. These tests use the real pass.
"""

from __future__ import annotations

import base64
import json
import random
import string
from typing import Any

import pytest
from redaction_verifier_gen import pem_body
from test_app_connection_calls import FakeMcp, FakeSeams, _call, approved, mcp  # noqa: F401

from kiro_crew.apps import app_redaction
from kiro_crew.apps import connection_calls as calls
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, SAMPLE_SLACK_BOT_TOKEN


def _rand(n: int, seed: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    # A fixed seed: an opaque vendor value with no repeating run.
    rng = random.Random(seed)
    return "".join(rng.choice(alphabet) for _ in range(n))


PEM = "-----BEGIN PRIVATE KEY-----\n" + pem_body(12) + "\n-----END PRIVATE KEY-----\n"
SIG = _rand(64, 5, "0123456789abcdef")
TOKEN = _rand(300, 6)

S3 = (
    "https://bucket.s3.amazonaws.com/a.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256"
    "&X-Amz-Credential=ASIAQ3EXAMPLE7KEYID0%2F20261224%2Fus-east-1%2Fs3%2Faws4_request"
    f"&X-Amz-Date=20261224T000000Z&X-Amz-Expires=300&X-Amz-Security-Token={TOKEN}"
    f"&X-Amz-SignedHeaders=host&X-Amz-Signature={SIG}"
)
GCS = (
    "https://storage.googleapis.com/b/o.txt?GoogleAccessId=x%40y.iam.gserviceaccount.com"
    f"&Expires=1798000000&Signature={_rand(200, 7)}"
)
GCS_V4 = (
    "https://storage.googleapis.com/b/o.txt?X-Goog-Algorithm=GOOG4-RSA-SHA256"
    "&X-Goog-Credential=x%40y.iam.gserviceaccount.com%2F20261224%2Fauto%2Fstorage%2Fgoog4_request"
    f"&X-Goog-Date=20261224T000000Z&X-Goog-Expires=600&X-Goog-SignedHeaders=host&X-Goog-Signature={SIG}"
)
S3_V2 = (
    "https://bucket.s3.amazonaws.com/a.pdf?AWSAccessKeyId=AKIAQ3EXAMPLE7KEYID0"
    f"&Expires=1798000000&Signature={_rand(28, 14)}%3D"
)
AZURE = (
    "https://acct.blob.core.windows.net/c/f.txt?sv=2024-01-01&se=2026-12-25&sr=b&sp=r"
    f"&sig={_rand(43, 8)}%3D"
)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _answer(structured: Any) -> dict[str, Any]:
    return {"content": [], "structuredContent": structured, "isError": False}


@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "structured",
    [
        {"type": "resource", "resource": {"uri": "file:///log.txt", "blob": _b64(PEM.encode())}},
        {
            "type": "image",
            "mimeType": "image/png",
            "data": _b64(b"\x89PNG\r\n\x1a\n" + PEM.encode()),
        },
        {"SessionToken": TOKEN},
        {"note": f"key {SAMPLE_AWS_SECRET}", "bot": SAMPLE_SLACK_BOT_TOKEN},
        {"url": f"https://files.example.com/a.pdf?X-Amz-Signature={SIG}"},
        {"url": S3 + f"&api_key={TOKEN}"},
        {
            "url": f"https://user:{SAMPLE_AWS_SECRET}@bucket.s3.amazonaws.com/a?X-Amz-Signature={SIG}"
        },
        {"url": S3, "aws_secret_access_key": SAMPLE_AWS_SECRET},
        {"text": f"下载：{S3}。令牌{SAMPLE_SLACK_BOT_TOKEN}"},
        {"text": f"[file]({S3}){SAMPLE_SLACK_BOT_TOKEN}"},
        {"text": f"{S3};{SAMPLE_SLACK_BOT_TOKEN}"},
        {"text": f"{S3},{SAMPLE_SLACK_BOT_TOKEN}"},
        {"url": S3 + f"&X-Amz-Signature={SAMPLE_SLACK_BOT_TOKEN}"},
        {"url": S3 + f"#{SAMPLE_SLACK_BOT_TOKEN}"},
        {
            "url": "https://evil.execute-api.us-east-1.amazonaws.com/?X-Amz-Algorithm=AWS4-HMAC-SHA256"
            f"&X-Amz-Date=20261224T000000Z&X-Amz-Signature={SIG}"
            f"&X-Amz-Security-Token={SAMPLE_SLACK_BOT_TOKEN}"
        },
        {"url": S3.replace(TOKEN, SAMPLE_SLACK_BOT_TOKEN)},
    ],
    ids=[
        "blob",
        "image",
        "field-name",
        "plain",
        "signature-on-another-host",
        "token-in-link",
        "userinfo",
        "beside-link",
        "glued-cjk",
        "glued-markdown",
        "glued-semicolon",
        "glued-comma",
        "repeated-signature",
        "fragment",
        "other-aws-host",
        "token-shaped-security-token",
    ],
)
async def test_an_answer_holding_a_credential_is_refused_whole(
    mcp: tuple[FakeMcp, FakeSeams], structured: Any  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.result = _answer(structured)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "credential_in_answer")
    assert err.value.message == "The answer holds a credential and is not handed over." + (
        calls._MAY_HAVE_RUN
    )
    shown = json.dumps(err.value.body())
    assert TOKEN not in shown and SAMPLE_AWS_SECRET not in shown


ORDINARY: dict[str, Any] = {
    "paging": {
        "nextToken": _b64(bytes(range(96))),
        "nextPageToken": _rand(120, 9),
        "pageToken": _rand(60, 10),
        "cursor": _rand(48, 11),
        "response_metadata": {"next_cursor": "dXNlcjpVMDYxTkZUVDI="},
        "nextSyncToken": "CPjL" + _rand(30, 12),
        "NextContinuationToken": _b64(bytes(range(110))),
    },
    "ids": {
        "idempotencyToken": "6f1c2a9e-4b7d-4c1e-9a3f-2d8e5b0c7a41",
        "etag": '"9b2cf535f27731c974343645a3985328"',
        "sha": "4e1243bd22c66e76c2ba9eddc1f91394e57f9f83",
        "id": "AAMkAGI2" + _rand(100, 13),
        "key": "KAN-7",
    },
    "files": {
        "blob": _b64(b"%PDF-1.7\n" + bytes(range(256)) * 80),
        "image": {"type": "image", "mimeType": "image/png", "data": _b64(b"\x89PNG" + bytes(4000))},
    },
    "records": {
        "issue": {
            "key": "KAN-7",
            "fields": {"summary": "Login fails", "assignee": "ana@example.com"},
        },
        "mail": {"subject": "Q4 plan", "body": "<p>See attached. Token budget is 2k.</p>"},
        "event": {"summary": "Standup", "hangoutLink": "https://meet.google.com/abc-defg-hij"},
    },
    "s3": {"url": S3},
    "gcs": {"downloadUrl": GCS, "v4": GCS_V4},
    "azure": {"href": AZURE},
    "s3-v2": {"url": S3_V2},
    "s3-china": {"url": S3.replace(".amazonaws.com/", ".amazonaws.com.cn/")},
    "s3-regional": {"url": S3.replace("bucket.s3.", "bucket.s3.us-west-2.")},
    "link-in-cjk": {"text": f"下载：{S3}。五分钟内有效"},
    "link-in-markdown": {"text": f"[file]({AZURE}), done"},
    "link-in-text": {"text": f"Download it here: {S3} (valid five minutes)"},
}


@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(ORDINARY))
async def test_an_ordinary_answer_reaches_the_app_byte_identical(
    mcp: tuple[FakeMcp, FakeSeams], name: str  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.result = _answer(ORDINARY[name])
    result = await _call()
    assert json.dumps(result["structuredContent"]) == json.dumps(ORDINARY[name])


def test_the_check_returns_the_answer_it_was_given() -> None:
    answer = _answer({"url": S3})
    assert app_redaction.checked_answer_for_app(answer) is answer


def test_an_answer_the_pass_cannot_check_is_not_handed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_text: str) -> str:
        raise RuntimeError("no policy")

    monkeypatch.setattr(app_redaction, "redacted_for_app", broken)
    with pytest.raises(RuntimeError):
        app_redaction.checked_answer_for_app(_answer({"a": "b"}))
