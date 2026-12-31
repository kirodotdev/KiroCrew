"""A page change that commits while a summary's prompt waits stops that prompt.

The prompt passed its session check under the old page; the send gate is memory only,
so the commit itself puts the Bot's waiting prompts on the gate's stop list, and the
next tick asks again under the new page.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.dashboard import page_summaries
from kiro_crew.dashboard_templates import catalog, instance

SLUG = "ada-bot"
PAGE = '<div><b data-dashboard-field="credits"></b></div>'
OTHER_PAGE = '<section><b data-dashboard-field="credits"></b></section>'


def _manifest(template_id: str) -> dict[str, Any]:
    return {
        "id": template_id,
        "version": 1,
        "title": template_id,
        "description": "A template these tests own.",
        "source": "builtin",
        "fields": {"credits": {"type": "number", "source": {"fold": "usage", "path": "credits"}}},
    }


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    root = tmp_path / "builtin"
    for template_id, page in (("fixture-board", PAGE), ("fixture-other", OTHER_PAGE)):
        directory = root / template_id
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(
            json.dumps(_manifest(template_id)), encoding="utf-8"
        )
        (directory / "template.html").write_text(page, encoding="utf-8")
    _floor_monkeypatch.setattr(catalog, "builtin_dir", lambda: root)
    from kiro_crew.config import live
    from kiro_crew.crew_log import emit as crew_log_emit

    # The gate's other checks pass, so its stop list is what decides.
    _floor_monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    _floor_monkeypatch.setattr(live, "snapshot", lambda: None)
    _floor_monkeypatch.setattr(page_summaries, "_PERMITS", set())
    yield


def _gate_refuses(permit: Any) -> bool:
    try:
        page_summaries._send_gate("", permit)
    except page_summaries._NotSent:
        return True
    return False


def test_a_page_apply_while_a_prompt_waits_stops_it() -> None:
    instance.adopt(SLUG, "fixture-board")
    with (
        page_summaries._pending_send(SLUG, "d1") as mine,
        page_summaries._pending_send("other", "d1") as theirs,
    ):
        assert not _gate_refuses(mine)  # checked under the old page, waiting to send
        instance.adopt(SLUG, "fixture-other")  # a new page commits
        assert _gate_refuses(mine)
        assert not _gate_refuses(theirs)  # another Bot's is not
    assert page_summaries._PERMITS == set()  # the permit goes with the prompt


def test_a_rollback_while_a_prompt_waits_stops_it() -> None:
    instance.adopt(SLUG, "fixture-board")
    instance.adopt(SLUG, "fixture-other")
    with page_summaries._pending_send(SLUG, "d1") as permit:
        instance.rollback(SLUG, 1)
        assert _gate_refuses(permit)


def test_a_page_change_with_nothing_waiting_keeps_no_permit() -> None:
    instance.adopt(SLUG, "fixture-board")
    instance.adopt(SLUG, "fixture-other")
    assert page_summaries._PERMITS == set()


def test_the_prompt_is_stopped_before_the_new_page_is_published(monkeypatch) -> None:
    """At the moment the new record lands, the old page's waiting prompt is already
    refused at the gate: no send slips between the two."""
    instance.adopt(SLUG, "fixture-board")
    real_write = instance._write
    at_publish: list[bool] = []

    held: dict[str, Any] = {}

    def write(directory: Any, name: str, body: str) -> None:
        if name == instance._RECORD_FILE:
            at_publish.append(_gate_refuses(held["permit"]))
        real_write(directory, name, body)

    monkeypatch.setattr(instance, "_write", write)
    with page_summaries._pending_send(SLUG, "d1") as held["permit"]:
        instance.adopt(SLUG, "fixture-other")
    assert at_publish == [True]


def test_the_session_check_reads_the_page_under_its_write_lock(monkeypatch) -> None:
    """A commit either lands before the check, which then reads the new page, or after
    it, and then stops the prompt the check let wait."""
    import contextlib

    inside = [False]
    seen: list[bool] = []
    real = instance.write_lock

    @contextlib.contextmanager
    def recording(slug: str) -> Any:
        with real(slug):
            inside[0] = True
            try:
                yield
            finally:
                inside[0] = False

    def applied(_slug: str) -> list[dict[str, Any]]:
        seen.append(inside[0])
        return []

    monkeypatch.setattr(instance, "write_lock", recording)
    monkeypatch.setattr(page_summaries, "applied_summaries", applied)
    with pytest.raises(page_summaries._NotSent):
        page_summaries._still_wanted(SLUG, {"name": "s", "from": [], "prompt": "p"}, "slot")
    assert seen == [True]
