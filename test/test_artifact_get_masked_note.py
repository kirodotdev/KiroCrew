"""``artifact_get`` must say when the content it returns is not the stored content.

The detail and version routes mask credentials and say so with
``content_redacted``. The tool's reply is the copy an agent edits and sends to
``artifact_update``, which stores the content it is sent, so a reply that looks
like the stored text gets its placeholders saved over the values they hide. The
reply carries a ``content: masked`` metadata line for such a read, and stays as
it was for a read that masked nothing.

The reads go through the real routes on a real store.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from artifacts_handlers_helpers import _request, isolated_store_fixture  # noqa: F401

from kiro_crew import mcp_core
from kiro_crew.dashboard.handlers.artifacts_parts.library_reads import (
    api_artifact_detail,
    api_artifact_version_detail,
)
from kiro_crew.mcp_core import _artifact_reemit_hint, _artifact_ref_link, _call_tool_inner
from kiro_crew.mcp_shared import drive_deferred
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.validation import MAX_RESPONSE_LEN, build_tool_response

_PATH = re.compile(r"^/api/artifacts/([^/]+)(?:/versions/(\d+))?$")
_OPEN = "\n\n--- content ---\n"
_END = "\n--- end content ---"
_TAG = "[REDACTED: credential]"
_NOTE = "content: masked."


def _route_get(path: str, *args, **kwargs) -> dict:
    m = _PATH.match(path)
    assert m, path
    slug, version = m.groups()
    if version is None:
        call = api_artifact_detail(_request(match={"slug": slug}))
    else:
        call = api_artifact_version_detail(_request(match={"slug": slug, "version": version}))
    resp = asyncio.run(call)
    body = json.loads(resp.body)
    if resp.status >= 400:
        return {"error": body.get("error", str(resp.status))}
    return body


@pytest.fixture(name="routes")
def routes_fixture(monkeypatch) -> None:
    monkeypatch.setattr(mcp_core, "_get", _route_get)


def _parts(reply: str) -> tuple[list[str], str]:
    """The metadata lines and the content of a document reply."""
    head, body = reply.split(_OPEN, 1)
    assert body.endswith(_END), reply[-200:]
    return head.split("\n"), body[: -len(_END)]


def _notes(meta: list[str]) -> list[str]:
    return [line for line in meta if line.startswith(_NOTE)]


_DEV_SETUP = "# Setup\n\n```yaml\nenvironment:\n  password: devonly42\n```\n"

_MASKED_DOCS = {
    "password-line": (_DEV_SETUP, "devonly42"),
    "bot-token": (f"# Runbook\n\nAlerts bot: {SAMPLE_SLACK_BOT_TOKEN}\n", SAMPLE_SLACK_BOT_TOKEN),
    "token-in-a-link": (
        f"# Hook\n\n[post](https://hooks.example.com/in?token={SAMPLE_SLACK_BOT_TOKEN})\n",
        SAMPLE_SLACK_BOT_TOKEN,
    ),
}


@pytest.mark.parametrize("text, value", _MASKED_DOCS.values(), ids=_MASKED_DOCS.keys())
def test_a_masked_read_says_so_above_the_content(isolated_store, routes, text, value) -> None:
    isolated_store.create(name="Dev setup", content=text, kind="markdown", slug="dev-setup")
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "dev-setup"}))
    meta, content = _parts(reply)
    assert value not in reply
    assert _TAG in content
    assert len(_notes(meta)) == 1, (
        "artifact_get returned content with a placeholder where the store holds a value, "
        f"and no metadata line says so: {meta}"
    )
    note = _notes(meta)[0]
    assert "Do not send this copy to artifact_update" in note
    assert "it would save placeholders over the hidden values" in note
    # The reply still carries everything an unmasked read carries.
    assert meta[0] == "slug: dev-setup"
    assert f"link: {_artifact_ref_link('dev-setup', 'Dev setup')}" in meta


def test_masked_note_allows_for_a_stored_placeholder(isolated_store, routes) -> None:
    text = f"# Runbook\n\n{_TAG}\nAlerts bot: {SAMPLE_SLACK_BOT_TOKEN}\n"
    isolated_store.create(name="Runbook", content=text, kind="markdown", slug="runbook")
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "runbook"}))
    meta, content = _parts(reply)
    (note,) = _notes(meta)
    assert content.count(_TAG) == 2
    assert SAMPLE_SLACK_BOT_TOKEN not in reply
    assert "each" not in note.lower() and "every" not in note.lower()
    assert "This read hid part of the stored content behind a [REDACTED: ...] placeholder" in note


def test_a_masked_past_version_says_so(isolated_store, routes) -> None:
    isolated_store.create(name="Dev setup", content=_DEV_SETUP, kind="markdown", slug="dev-setup")
    isolated_store.update("dev-setup", content="# Setup\n\nMoved to the vault.\n", snapshot=True)
    old, _ = _parts(
        drive_deferred(_call_tool_inner("artifact_get", {"slug": "dev-setup", "version": 1}))
    )
    live, live_text = _parts(
        drive_deferred(_call_tool_inner("artifact_get", {"slug": "dev-setup"}))
    )
    assert len(_notes(old)) == 1, old
    assert not _notes(live), live
    assert live_text == "# Setup\n\nMoved to the vault.\n"


def test_a_masked_widget_says_so_and_keeps_its_reemit_hint(isolated_store, routes) -> None:
    html = f"<p>token {SAMPLE_SLACK_BOT_TOKEN}</p>"
    isolated_store.create(name="Status", content=html, kind="widget", slug="status")
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "status"}))
    head, body = reply.split(_OPEN, 1)
    assert len(_notes(head.split("\n"))) == 1, head
    assert body == f"<p>token {_TAG}</p>\n\n" + _artifact_reemit_hint("status", "Status", "widget")


@pytest.mark.parametrize(
    "text",
    [
        "# Runbook\n\nRestart the worker, then page on-call.\n",
        # A placeholder the store itself holds hides nothing: the copy is the stored text.
        f"# Setup\n\n```yaml\n  password: {_TAG}\n```\n",
        "The read marks hidden text with a `content: masked.` line.\n",
    ],
    ids=["plain", "stored-placeholder", "note-words-in-the-text"],
)
def test_an_unmasked_read_is_the_stored_text_with_no_note(isolated_store, routes, text) -> None:
    isolated_store.create(name="Runbook", content=text, kind="markdown", slug="runbook")
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "runbook"}))
    meta, content = _parts(reply)
    assert content == text
    assert not _notes(meta), meta
    assert [line.split(":", 1)[0] for line in meta] == [
        "slug",
        "name",
        "kind",
        "version",
        "updated_at",
        "link",
    ]


@pytest.mark.parametrize(
    "payload",
    [
        # A route that masked and flagged it.
        {"content": f"password: {_TAG}", "content_redacted": True},
        # A reply with no flag: the tool's own pass is what masks it.
        {"content": f"token {SAMPLE_SLACK_BOT_TOKEN}"},
    ],
    ids=["flag-from-the-route", "masked-by-the-tool"],
)
def test_either_mask_alone_adds_the_note(monkeypatch, payload) -> None:
    doc = {"slug": "doc", "name": "Doc", "kind": "markdown", "version": 1, **payload}
    monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: doc)
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "doc"}))
    meta, content = _parts(reply)
    assert len(_notes(meta)) == 1, meta
    assert _TAG in content and SAMPLE_SLACK_BOT_TOKEN not in reply


def test_a_masked_reply_past_the_cut_keeps_both_notes_and_its_end_line(monkeypatch) -> None:
    text = f"token {SAMPLE_SLACK_BOT_TOKEN}\n" + "a line of notes\n" * 10_000
    doc = {"slug": "big", "name": "Big", "kind": "markdown", "version": 1, "content": text}
    monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: doc)
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "big"}))
    assert len(reply) <= MAX_RESPONSE_LEN
    assert build_tool_response(reply)["content"][0]["text"] == reply
    meta, content = _parts(reply)
    assert len(_notes(meta)) == 1, meta
    assert any("characters are shown" in line for line in meta), meta
    assert content.startswith(f"token {_TAG}\n")


def test_an_error_reply_carries_no_note(isolated_store, routes) -> None:
    reply = drive_deferred(_call_tool_inner("artifact_get", {"slug": "missing"}))
    assert reply.startswith("Error:"), reply
    assert _NOTE not in reply
