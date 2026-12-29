"""``kirocrew learn add`` and ``learn list`` while a memory provider replaces Crew's memory.

The verbs go through the gateway's ``/api/lessons``. Each test runs the ``_learn`` entry
point with its gateway calls answered by the real route handlers, built in-process the
way the route tests build them, over the fixture provider app, and compares what the
command prints and its exit code with what the provider holds.

* A lesson the provider declines because a stored one covers it (``outcome: deduped``,
  with ``ok: true`` and that lesson as ``winner``) is reported as Crew's own branch
  reports its ``deduped`` outcome, not saved (exit 0), and the stored lesson is named.
* ``learn list`` prints every lesson the route counts, once and oldest first, past one
  window too and when a lesson is written, changed or removed between two calls.
* A list answer with no lesson list prints its reason on stderr and exits 1; an empty
  provider still prints nothing, exit 0.
* A stored or refused lesson, rows within one window and the ``lessons_withheld`` note
  keep their lines.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import urllib.error
import urllib.parse

import pytest
from member_memory_helpers import env  # noqa: F401 -- the fixture is requested by name
from member_memory_helpers import make_request
from memory_provider_helpers import FIXTURE_ID, fixture_provider, set_provider

from kiro_crew import cli_commands, cli_commands_gateway_api, cli_memory_provider, loopback_http
from kiro_crew.dashboard.handlers import cron_lessons
from kiro_crew.memory_provider.contract import MemoryItem, Page, WriteResult

pytestmark = pytest.mark.xdist_group("memory_provider")

#: The key ``cli_memory_provider._call`` sends.
CLI_SESSION = "dashboard:ui"
STORED = "Run the unit tests with uv run pytest."
REWORDED = "Use uv run pytest to run the unit tests."
COVERED = "Not saved: an existing lesson already covers this"
UNSETTLED = "(the lessons changed while they were listed: run `kirocrew learn list` again)"


@pytest.fixture
def served(monkeypatch, tmp_path, env):  # noqa: F811 -- the imported fixture
    env.state.push_refresh = lambda *_a: None
    env.state._background_tasks = set()
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as fixture:
        fixture.env = env
        set_provider("replace", FIXTURE_ID)
        yield fixture


def _bridge(served, monkeypatch, on_get=None) -> None:
    """Answer the CLI's gateway calls with the real ``/api/lessons`` handlers.

    ``on_get(n)`` runs after the n-th GET is answered; what it returns, if anything,
    replaces that answer.
    """
    handlers = {"GET": cron_lessons.api_lessons, "POST": cron_lessons.api_lessons_create}
    gets: list[str] = []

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

        answered = json.loads(asyncio.run(answer()).text)
        if method == "GET":
            gets.append(path)
            if on_get is not None:
                answered = on_get(len(gets)) or answered
        return answered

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


def _holding(served, monkeypatch, count: int) -> list[MemoryItem]:
    """The provider answers *count* lessons, 50 to a page; the list can change between calls."""
    items = [_item(i) for i in range(count)]

    async def listed(scope, cursor, kinds, status):
        start = int(cursor or 0)
        more = start + 50 < len(items)
        return Page(tuple(items[start : start + 50]), str(start + 50) if more else None)

    monkeypatch.setattr(served.fixture, "list", listed)
    return items


def _item(i: int, stamp: float | None = None) -> MemoryItem:
    at = 1_000.0 + i if stamp is None else stamp
    return MemoryItem(
        f"m{i}", "rule", f"Lesson {i:04d}: run step {i}.", created_at=at, updated_at=at
    )


def _list(capsys) -> tuple[int, list[str], str]:
    code = 0
    try:
        cli_commands._learn(argparse.Namespace(learn_action="list"))
    except SystemExit as stop:
        code = int(stop.code or 0)
    out = capsys.readouterr()
    return code, [line[2:] for line in out.out.splitlines() if line.startswith("- ")], out.err


def test_learn_list_past_the_old_window_lists_every_lesson(served, monkeypatch, capsys) -> None:
    _bridge(served, monkeypatch)
    rules = [f"Lesson {i:03d}: run tool-{i} before step-{i}." for i in range(230)]
    for rule in rules:
        _add(capsys, rule)
    # Adds in one clock tick share a stamp, and the route orders those by their id.
    held = sorted(served.items(), key=lambda item: (item["updated_at"], item["id"]))
    assert len(held) == 230 and _list(capsys) == (0, [item["text"] for item in held], "")


@pytest.mark.parametrize("count,printed", [(200, 200), (201, 201), (501, 501), (1005, 1000)])
def test_learn_list_prints_every_lesson_the_route_counts(
    served, monkeypatch, capsys, count, printed
) -> None:
    # Past the route's 1,000-lesson scan the route counts 1,000, as its own list does.
    items = _holding(served, monkeypatch, count)
    _bridge(served, monkeypatch)
    assert _list(capsys) == (0, [item.text for item in items[:printed]], "")


def test_learn_list_past_a_gateway_that_answers_shorter_windows(
    served, monkeypatch, capsys
) -> None:
    # A gateway that caps a window below what this CLI asks for still leaves no gap.
    items = _holding(served, monkeypatch, 501)
    monkeypatch.setattr(cron_lessons, "LESSON_LIST_LIMIT_MAX", 200)
    _bridge(served, monkeypatch)
    assert _list(capsys) == (0, [item.text for item in items], "")


@pytest.mark.parametrize(
    "changes",
    [{1: "write"}, {1: "edit"}, {1: "remove"}, {2: "remove-old"}, {1: "write", 2: "unwrite"}],
    ids=["written", "changed", "removed", "removed-before-the-check", "written-and-removed"],
)
def test_learn_list_prints_each_lesson_once_when_one_changes_between_calls(
    served, monkeypatch, capsys, changes
) -> None:
    # 600 lessons: the newest window, the older one, then the newest again as the check.
    items = _holding(served, monkeypatch, 600)

    def change(n: int) -> None:
        what = changes.get(n)
        if what == "write":
            items.append(_item(600))
        elif what == "unwrite":
            items.pop()  # the lesson written after the first call
        elif what == "edit":
            items[50] = _item(50, stamp=2_000.0)  # an edit makes it the newest
        elif what in ("remove", "remove-old"):
            del items[300 if what == "remove" else 30]

    _bridge(served, monkeypatch, on_get=change)
    listed = _list(capsys)
    held = sorted(items, key=lambda item: item.updated_at or 0.0)  # as changed by now
    assert listed == (0, [item.text for item in held], "")


def test_learn_list_that_never_holds_still_says_so(served, monkeypatch, capsys) -> None:
    items = _holding(served, monkeypatch, 600)
    _bridge(served, monkeypatch, on_get=lambda n: items.append(_item(600 + n)))
    code, rows, err = _list(capsys)
    assert (code, err) == (0, f"{UNSETTLED}\n") and len(rows) >= 600
    assert set(rows) <= {item.text for item in items}


def test_learn_list_failing_on_a_later_window_prints_none_of_it(
    served, monkeypatch, capsys
) -> None:
    _holding(served, monkeypatch, 600)
    _bridge(
        served, monkeypatch, on_get=lambda n: {"ok": False, "error": "HTTP 500"} if n == 2 else None
    )
    assert _list(capsys) == (1, [], "Lessons not listed: HTTP 500\n")


def test_learn_list_within_one_window_keeps_its_lines(served, monkeypatch, capsys) -> None:
    items = _holding(served, monkeypatch, 3)
    _bridge(served, monkeypatch)
    assert _list(capsys) == (0, [item.text for item in items], "")


def test_learn_list_of_an_empty_provider_prints_nothing(served, monkeypatch, capsys) -> None:
    _bridge(served, monkeypatch)
    assert _list(capsys) == (0, [], "")


def test_learn_list_with_a_withheld_answer_keeps_its_note(served, monkeypatch, capsys) -> None:
    _bridge(served, monkeypatch)
    served.health.port = None  # the provider app stops answering
    assert _list(capsys) == (0, [], "(lessons unavailable: provider_unavailable)\n")


@pytest.mark.parametrize("failing,shown", [(2, 100), (0, 0)], ids=["older-window", "check-read"])
def test_learn_list_with_a_later_window_withheld_names_why(
    failing, shown, served, monkeypatch, capsys
) -> None:
    # The provider fails one GET of each walk's three: its older window, or the check read.
    items = _holding(served, monkeypatch, 600)
    withheld = {"lessons": [], "total": 0, "lessons_withheld": "provider_unavailable"}
    _bridge(served, monkeypatch, on_get=lambda n: withheld if n % 3 == failing else None)
    note = "(lessons unavailable: provider_unavailable)\n"
    assert _list(capsys) == (0, [item.text for item in items[shown:]], note)


@pytest.mark.parametrize(
    "status,body,reason",
    [
        (
            403,
            b'{"error": "owner authorization required", "code": "owner_only"}',
            "owner authorization required",
        ),
        (500, b"500 Internal Server Error\n\nServer got itself in trouble", "HTTP 500"),
    ],
    ids=["owner-only", "http-500-no-json"],
)
def test_learn_list_on_an_error_answer_says_why_and_exits_1(
    served, monkeypatch, capsys, status, body, reason
) -> None:
    # The gateway answers the CLI's real ``_call`` with an HTTP error, as the
    # ``_call`` tests in test_memory_provider_paths.py stand it in.
    monkeypatch.setattr(cli_commands_gateway_api, "_client_port", lambda port: 1)
    monkeypatch.setattr(cli_commands_gateway_api, "_internal_secret", lambda port: "s")

    def refused(req, timeout):
        raise urllib.error.HTTPError(req.full_url, status, "no", {}, io.BytesIO(body))

    monkeypatch.setattr(loopback_http, "loopback_urlopen", refused)
    assert _list(capsys) == (1, [], f"Lessons not listed: {reason}\n")
