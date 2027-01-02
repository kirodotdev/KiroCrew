"""``artifact_revert`` must not write a past version's masked read back as the live text.

The version route masks credentials and suspicious URLs and says so with
``content_redacted``. The dashboard's Revert stops on that flag, and so must the
agent tool: a tool that sent the masked text as the new live content would put
the placeholder over the hidden value in the record for good.

The version read goes through the real route on a real store; the PATCH is
recorded, so the test counts the writes the tool sends.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from artifacts_handlers_helpers import _request, isolated_store_fixture  # noqa: F401

from kiro_crew import mcp_core
from kiro_crew.dashboard.handlers.artifacts_parts.library_reads import (
    api_artifact_version_detail,
)
from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.mcp_shared import drive_deferred
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

_VERSION_PATH = re.compile(r"^/api/artifacts/([^/]+)/versions/(\d+)$")


def _route_get(path: str, *args, **kwargs) -> dict:
    m = _VERSION_PATH.match(path)
    assert m, path
    resp = asyncio.run(
        api_artifact_version_detail(_request(match={"slug": m.group(1), "version": m.group(2)}))
    )
    body = json.loads(resp.body)
    if resp.status >= 400:
        return {"error": body.get("error", str(resp.status))}
    return body


@pytest.fixture(name="patches")
def patches_fixture(monkeypatch):
    sent: list[tuple[str, dict]] = []

    def _record(path, body, *args, **kwargs):
        sent.append((path, body))
        return {"slug": "runbook", "version": 4}

    monkeypatch.setattr(mcp_core, "_get", _route_get)
    monkeypatch.setattr(mcp_core, "_patch", _record)
    return sent


def _seed(store, v2_text: str) -> None:
    store.create(name="Runbook", content="# Runbook v1", kind="markdown", slug="runbook")
    store.update("runbook", content=v2_text, snapshot=True)
    store.update("runbook", content="# Runbook v3 (broken)", snapshot=True)


def test_revert_to_a_masked_version_writes_nothing(isolated_store, patches) -> None:
    v2 = f"# Runbook v2\n\nBot token for the alerts bot: {SAMPLE_SLACK_BOT_TOKEN}\n"
    _seed(isolated_store, v2)
    reply = drive_deferred(
        _call_tool_inner("artifact_revert", {"slug": "runbook", "target_version": 2})
    )
    written = [body.get("content", "") for _, body in patches]
    assert not written, (
        f"artifact_revert sent {len(written)} write(s) of v2's masked read "
        f"({sum('[REDACTED' in w for w in written)} carrying a [REDACTED] placeholder) and "
        f"replied {reply.splitlines()[0]!r}; the stored v2 holds the real value"
    )
    assert not reply.startswith("Reverted"), reply
    assert "nothing was written" in reply.lower(), reply


def test_revert_to_an_unmasked_version_still_writes_it(isolated_store, patches) -> None:
    _seed(isolated_store, "# Runbook v2\n\nRestart the worker, then page on-call.\n")
    reply = drive_deferred(
        _call_tool_inner("artifact_revert", {"slug": "runbook", "target_version": 2})
    )
    assert [b["content"] for _, b in patches] == [
        "# Runbook v2\n\nRestart the worker, then page on-call.\n"
    ]
    assert patches[0][1]["event_type"] == "reverted" and patches[0][1]["from_version"] == 2
    assert reply.startswith("Reverted runbook to v2's content."), reply
