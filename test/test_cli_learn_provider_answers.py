"""``kirocrew learn add`` while a memory provider replaces Crew's memory.

The verb goes through the gateway's ``POST /api/lessons``. Each test runs the ``_learn``
entry point with its gateway calls answered by the real route handlers, built in-process
the way the route tests build them, over the fixture provider app, and compares what the
command prints and its exit code with what the provider holds.

* A lesson the provider declines because a stored one covers it (``outcome: deduped``,
  with ``ok: true`` and that lesson as ``winner``) is reported as Crew's own branch
  reports its ``deduped`` outcome, not saved (exit 0), and the stored lesson is named.
* A stored or refused lesson keeps its line.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import urllib.parse

import pytest
from member_memory_helpers import env  # noqa: F401 -- the fixture is requested by name
from member_memory_helpers import make_request
from memory_provider_helpers import FIXTURE_ID, fixture_provider, set_provider

from kiro_crew import cli_commands, cli_memory_provider
from kiro_crew.dashboard.handlers import cron_lessons
from kiro_crew.memory_provider.contract import WriteResult

pytestmark = pytest.mark.xdist_group("memory_provider")

#: The key ``cli_memory_provider._call`` sends.
CLI_SESSION = "dashboard:ui"
STORED = "Run the unit tests with uv run pytest."
REWORDED = "Use uv run pytest to run the unit tests."
COVERED = "Not saved: an existing lesson already covers this"


@pytest.fixture
def served(monkeypatch, tmp_path, env):  # noqa: F811 -- the imported fixture
    env.state.push_refresh = lambda *_a: None
    env.state._background_tasks = set()
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as fixture:
        fixture.env = env
        set_provider("replace", FIXTURE_ID)
        yield fixture


def _bridge(served, monkeypatch) -> None:
    """Answer the CLI's gateway calls with the real ``/api/lessons`` handlers."""
    handlers = {"GET": cron_lessons.api_lessons, "POST": cron_lessons.api_lessons_create}

    def call(method, path, body, port):
        parsed = urllib.parse.urlsplit(path)
        query = dict(urllib.parse.parse_qsl(parsed.query)) or None

        async def answer():
            # Built on the loop: a mocked request needs a running one.
            request = make_request(
                served.env.state,
                parsed.path,
                method=method,
                body=body,
                query=query,
                internal=True,
                session=CLI_SESSION,
            )
            return await handlers[method](request)

        return json.loads(asyncio.run(answer()).text)

    monkeypatch.setattr(cli_memory_provider, "_call", call)


def _add(capsys, rule: str) -> tuple[int, str, str]:
    code = 0
    try:
        cli_commands._learn(
            argparse.Namespace(
                learn_action="add", rule=rule, category="knowledge", negative=None, applies=None
            )
        )
    except SystemExit as stop:
        code = int(stop.code or 0)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_a_lesson_the_provider_declines_as_covered_is_not_reported_saved(
    served, monkeypatch, capsys
) -> None:
    _bridge(served, monkeypatch)
    assert _add(capsys, STORED)[0] == 0
    real_put = served.fixture.put

    async def by_meaning(scope, item, key, item_id=None, *, expected_revision=None):
        # A provider whose dedup is by meaning declines the reworded lesson and names
        # the stored one, as Crew's own memory answers a topic-overlap duplicate.
        if item.text == REWORDED:
            stored = served.items()[0]
            return WriteResult("deduped", stored["id"], "semantic_similarity", winner=STORED)
        return await real_put(scope, item, key, item_id, expected_revision=expected_revision)

    monkeypatch.setattr(served.fixture, "put", by_meaning)
    code, out, err = _add(capsys, REWORDED)
    assert [i["text"] for i in served.items()] == [STORED]
    assert out == f"{COVERED} (semantic_similarity)\n  The stored lesson that covers it: {STORED}\n"
    assert err == "" and code == 0


def test_the_same_lesson_added_twice_is_not_reported_saved_twice(
    served, monkeypatch, capsys
) -> None:
    _bridge(served, monkeypatch)
    _add(capsys, STORED)
    code, out, err = _add(capsys, STORED)
    assert len(served.items()) == 1
    assert out == f"{COVERED}\n  The stored lesson that covers it: {STORED}\n"
    assert err == "" and code == 0


def test_a_covered_lesson_with_no_winner_named_says_only_that_it_was_not_saved(
    served, monkeypatch, capsys
) -> None:
    async def unnamed(scope, item, key, item_id=None, *, expected_revision=None):
        return WriteResult("deduped", "m1", "overlaps_existing")

    _bridge(served, monkeypatch)
    monkeypatch.setattr(served.fixture, "put", unnamed)
    code, out, err = _add(capsys, STORED)
    assert out == f"{COVERED} (overlaps_existing)\n" and err == "" and code == 0


@pytest.mark.parametrize(
    "rule,said,code",
    [
        (STORED, (f"Saved (inserted): {STORED}\n", ""), 0),
        ("The current model is auto.", ("", "Lesson NOT saved: volatile_session_fact\n"), 1),
    ],
    ids=["inserted", "refused"],
)
def test_a_stored_or_refused_lesson_keeps_its_line(
    served, monkeypatch, capsys, rule, said, code
) -> None:
    _bridge(served, monkeypatch)
    assert _add(capsys, rule) == (code, *said)
    assert [i["text"] for i in served.items()] == ([STORED] if code == 0 else [])
