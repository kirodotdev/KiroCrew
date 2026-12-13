"""``file_send`` must not report an upload whose reply was lost as a failed upload.

Each upload leg waits on the gateway through ``mcp_core._post`` (30 s), and the
gateway keeps uploading when that wait ends: a large file on a slow link takes
longer. ``_post`` marks that answer ``transport_error``. Read as "upload failed",
it makes the agent call ``file_send`` again, and the person gets the file twice.

The tool runs through the real ``_post`` and ``_send``; only the socket is
replaced. A lost reply raises the ``TimeoutError`` urllib raises when the gateway
has not answered in time, and a refusal is the endpoint's HTTP error with its
JSON body.
"""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.messaging import file_send

#: The real ``mcp_core._post``, bound at import: the test conftest replaces it with
#: a recorder for every test, and these tests drive the real transport.
_REAL_POST = mcp_core._post

_BASE = "http://127.0.0.1:9"
_CHANNEL = "/api/channel/upload-file"
_SLACK = "/api/slack/upload-file"
#: The socket raises urllib's read timeout for this reply.
_LOST = None
_TOO_LONG = (
    400,
    {
        "error": "description exceeds the telegram caption cap of 1024 characters",
        "code": "too_long_for_channel",
    },
)
_REFUSED = (413, {"error": "file is over the channel's upload limit", "code": "file_too_large"})


class _Gateway:
    """Scripted gateway replies, keyed by path, consumed in order."""

    def __init__(self) -> None:
        self.replies: dict[str, list[tuple[int, dict[str, Any]] | None]] = {}
        self.asked: list[str] = []

    def urlopen(self, req, timeout=None, unix_socket_path=None):
        path = req.full_url.removeprefix(_BASE)
        self.asked.append(path)
        queue = self.replies.get(path)
        reply = queue.pop(0) if queue else (200, {"ok": True})
        if reply is _LOST:
            raise TimeoutError("timed out")
        status, body = reply
        data = io.BytesIO(json.dumps(body).encode())
        if status != 200:
            raise urllib.error.HTTPError(req.full_url, status, "refused", Message(), data)
        return data


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Gateway:
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    gw = _Gateway()
    monkeypatch.setattr(mcp_core, "_post", _REAL_POST)
    monkeypatch.setattr(mcp_core, "_resolve_api_target", lambda: (_BASE, ""))
    monkeypatch.setattr(mcp_core, "_internal_secret", lambda: "secret")
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "")
    monkeypatch.setattr(mcp_core, "_api_urlopen", gw.urlopen)
    return gw


def _file_send(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    linked: bool,
    identity: tuple[str, str | None],
    description: str = "",
) -> str:
    """Send one file; *linked* gives the caller a strict key, so the channel leg runs."""
    src = tmp_path / "report.txt"
    src.write_text("quarterly numbers", encoding="utf-8")
    key = ("dashboard:s1", "") if linked else ("", "")
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: key)
    monkeypatch.setattr(mcp_core, "_classify_slack_identity", lambda: identity)
    return file_send("file_send", {"path": str(src), "description": description})


def _says_outcome_unknown(out: str, leg: str) -> None:
    assert f"({leg} upload outcome unknown: timed out." in out
    assert "may still deliver this file" in out
    assert "Do not send it again; look at the destination first." in out


def test_a_channel_upload_whose_reply_was_lost_is_not_reported_as_failed(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gateway.replies[_CHANNEL] = [_LOST]

    out = _file_send(monkeypatch, tmp_path, linked=True, identity=("unresolved", None))

    assert out.startswith("File sent: report.txt")
    assert "channel upload failed" not in out
    _says_outcome_unknown(out, "channel")


def test_an_uncaptioned_retry_whose_reply_was_lost_is_not_an_error(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gateway.replies[_CHANNEL] = [_TOO_LONG, _LOST]

    out = _file_send(
        monkeypatch, tmp_path, linked=True, identity=("unresolved", None), description="notes"
    )

    assert gateway.asked.count(_CHANNEL) == 2
    assert out.startswith("File sent: report.txt (notes)")
    _says_outcome_unknown(out, "channel")
    assert "(description not sent: description exceeds the telegram caption cap" in out


@pytest.mark.parametrize("captioned", [False, True], ids=["first-try", "uncaptioned-retry"])
def test_a_slack_upload_whose_reply_was_lost_is_not_reported_as_failed(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, captioned: bool
) -> None:
    gateway.replies[_SLACK] = [_TOO_LONG, _LOST] if captioned else [_LOST]

    out = _file_send(
        monkeypatch,
        tmp_path,
        linked=False,
        identity=("non_slack", None),
        description="notes" if captioned else "",
    )

    assert gateway.asked.count(_SLACK) == (2 if captioned else 1)
    assert out.startswith("File sent: report.txt")
    assert "Slack upload failed" not in out
    _says_outcome_unknown(out, "Slack")
    assert ("(description not sent: description exceeds" in out) is captioned


@pytest.mark.parametrize(
    ("path", "linked", "identity", "clause"),
    [
        (_CHANNEL, True, ("unresolved", None), "(channel upload failed: "),
        (_SLACK, False, ("non_slack", None), "(Slack upload failed: "),
    ],
    ids=["channel", "slack"],
)
def test_a_refused_upload_keeps_its_upload_failed_text(
    gateway: _Gateway,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    path: str,
    linked: bool,
    identity: tuple[str, str | None],
    clause: str,
) -> None:
    gateway.replies[path] = [_REFUSED]

    out = _file_send(monkeypatch, tmp_path, linked=linked, identity=identity)

    assert f"{clause}file is over the channel's upload limit)" in out
    assert "outcome unknown" not in out
