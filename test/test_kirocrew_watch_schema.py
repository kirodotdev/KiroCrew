"""``kirocrew-watch``'s real stdio answers, checked against the official Events schema.

The schema is a pinned copy of ``schema/beta/schema.json`` from
``modelcontextprotocol/ext-events`` (Apache-2.0; source commit and licence in
``test/fixtures/mcp_events_schema/``). Every answer here comes off a real server
child over stdio: the MCP SDK frames and serializes it, so a shape the SDK or this
server gets wrong fails here. Only the provider read is a stand-in, so no ``gh``
runs: the child builds the real server around a probe that reads the pull
requests' state from a file the test writes between exchanges. The server keeps
no state, so each exchange is a fresh child and the cursors carry across, as they
do across a restart.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from test_kirocrew_watch_stdio import EVENTS, _exchange, _modern

#: Same group as the stdio cases, so the server children start one after another.
pytestmark = pytest.mark.xdist_group("kirocrew_watch_stdio")

SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "mcp_events_schema" / "schema.json").read_text(
        encoding="utf-8"
    )
)
PR = "https://github.com/acme/app/pull/7"
EXTRA = "https://github.com/acme/app/pull/8"
RUN = "https://github.com/acme/app/actions/runs/42"

#: The real server, with the provider read standing in: ``reads.json`` in the
#: working folder maps each subject to its state, fingerprint and end time.
CHILD = """
import json
from pathlib import Path

from kiro_crew.monitoring.github_workflow_run import GitHubWorkflowRunProbeResult
from kiro_crew.monitoring.models import MonitorObservation, MonitorObservationStatus
from kiro_crew.monitoring.pull_request import PullRequestProbeResult, provider_error_result
from kiro_crew.monitoring.models import ProviderErrorKind
from kirocrew_watch.server import create_server
from kirocrew_watch.watch import Watch


def pull_request(url, row):
    canonical = {
        "blocking_review": "none",
        "checks": {"failed": [], "passed": ["build"], "pending": [], "unknown": []},
        "checks_complete": True, "draft": False, "head_revision": "abc123",
        "kind": "github_pull_request", "mergeability": "mergeable",
        "review_decision": "approved", "review_threads_complete": True,
        "state": row["state"], "target": url, "unresolved_review_threads": 0,
    }
    observation = MonitorObservation(row["fp"], MonitorObservationStatus.PENDING)
    return PullRequestProbeResult(
        response=None, canonical=canonical, observation=observation,
        ended_at=row.get("at", ""),
    )


def run(row):
    canonical = {
        "conclusion": row.get("conclusion", ""), "event": "push", "head_revision": "abc123",
        "kind": "github_workflow_run", "status": row["state"],
        "target": "github.com/acme/app/actions/runs/42", "workflow_name": "CI",
    }
    observation = MonitorObservation(row["state"], MonitorObservationStatus.PENDING)
    return GitHubWorkflowRunProbeResult(
        response=None, canonical=canonical, observation=observation,
        completed_at=row.get("at", ""),
    )


async def probe(kind, subjects):
    rows = json.loads(Path("reads.json").read_text())
    out = {}
    for subject in subjects:
        row = rows[subject]
        if row.get("error"):
            out[subject] = provider_error_result(ProviderErrorKind(row["error"]), "provider_x")
        elif kind == "github_workflow_run":
            out[subject] = run(row)
        else:
            out[subject] = pull_request(subject, row)
    return out


# A fixed clock, well after every time in the fixtures, so maxAgeMs filters the
# same way on any runner.
create_server(Watch(probe, clock=lambda: 1_798_279_200.0)).run("stdio")
"""


def _valid(name: str, value: object) -> None:
    validator = jsonschema.Draft202012Validator(
        {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]}
    )
    errors = [f"{list(e.path)}: {e.message}" for e in validator.iter_errors(value)]
    assert not errors, (name, errors)


def _poll(n: int, name: str, args: dict[str, Any], cursor: str | None, **extra: Any) -> dict:
    return _modern(n, "events/poll", {"name": name, "arguments": args, "cursor": cursor, **extra})


def test_real_stdio_answers_match_the_official_events_schema(tmp_path: Path) -> None:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    reads = tmp_path / "reads.json"

    def exchange(rows: dict[str, Any], messages: list[dict[str, Any]]) -> dict[int, Any]:
        reads.write_text(json.dumps(rows), encoding="utf-8")
        return _exchange(tmp_path, messages, (str(script),))

    open_rows = {
        PR: {"state": "open", "fp": "a"},
        EXTRA: {"state": "open", "fp": "e"},
        RUN: {"state": "in_progress"},
    }
    changed_args = {"url": PR, "also_wake_on": [EXTRA]}
    stale = base64.urlsafe_b64encode(json.dumps({"v": 0, "k": "x"}).encode()).decode()
    first = exchange(
        open_rows,
        [
            _modern(1, "server/discover", {}),
            _modern(2, "events/list", {}),
            _poll(3, "pull_request.changed", changed_args, None),
            _poll(4, "pull_request.ended", {"url": PR}, None),
            _poll(5, "workflow_run.completed", {"url": RUN}, None),
            _poll(10, "pull_request.ended", {"url": PR}, stale.rstrip("=")),
        ],
    )
    _valid("EventsCapability", first[1]["result"]["capabilities"]["extensions"][EVENTS])
    _valid("ListEventsResultResponse", first[2])
    for n in (3, 4, 5, 10):
        _valid("PollEventsResultResponse", first[n])
        assert first[n]["result"]["events"] == []
    # An older cursor format: a reset to now with truncated, never an error.
    assert first[10]["result"]["truncated"] is True

    ended_rows = {
        PR: {"state": "merged", "fp": "b", "at": "2026-12-26T09:02:41Z"},
        EXTRA: {"state": "closed", "fp": "e2", "at": "2026-12-26T08:00:00Z"},
        RUN: {"state": "completed", "conclusion": "success", "at": "2026-12-26T07:00:00Z"},
    }
    second = exchange(
        ended_rows,
        [
            _poll(6, "pull_request.changed", changed_args, first[3]["result"]["cursor"]),
            _poll(7, "pull_request.ended", {"url": PR}, first[4]["result"]["cursor"]),
            _poll(8, "workflow_run.completed", {"url": RUN}, first[5]["result"]["cursor"]),
            _poll(9, "pull_request.ended", {"url": PR}, first[4]["result"]["cursor"], maxAgeMs=1),
            _poll(11, "pull_request.ended", {"url": PR}, None),
            _poll(12, "site.changed", {"url": PR}, None),
            _poll(13, "pull_request.ended", {"url": PR}, "not a cursor"),
        ],
    )
    for n in (6, 7, 8, 9):
        _valid("PollEventsResultResponse", second[n])
    assert [e["timestamp"] for e in second[7]["result"]["events"]] == ["2026-12-26T09:02:41Z"]
    assert [e["timestamp"] for e in second[8]["result"]["events"]] == ["2026-12-26T07:00:00Z"]
    # The extra's close is the same upstream event wherever it is matched.
    extra_end = [e for e in second[6]["result"]["events"] if e["data"]["change"] == "ended"]
    assert [e["timestamp"] for e in extra_end] == ["2026-12-26T08:00:00Z"]
    # Older than maxAgeMs: passed over, cursor moved, truncated.
    assert second[9]["result"]["events"] == [] and second[9]["result"]["truncated"] is True
    assert second[11]["error"]["data"]["reason"] == "already_ended"
    _valid("JSONRPCErrorResponse", second[11])
    _valid("JSONRPCErrorResponse", second[12])
    _valid("NotFoundError", second[12]["error"])
    _valid("JSONRPCErrorResponse", second[13])
    assert second[13]["error"]["code"] == -32602

    forbidden = exchange(
        {**open_rows, PR: {"state": "open", "fp": "a", "error": "authorization"}},
        [_poll(14, "pull_request.changed", changed_args, first[3]["result"]["cursor"])],
    )
    _valid("JSONRPCErrorResponse", forbidden[14])
    _valid("ForbiddenError", forbidden[14]["error"])
