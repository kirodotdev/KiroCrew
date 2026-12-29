"""``/to-chat`` on a cron job whose result shows a picture adds no second copy.

The executor's auto-inject writes a run's ``# Cron Job Result`` row into the job's
tab and its ``cron:<id>`` transcript. ``POST /api/crons/{id}/to-chat`` re-surfaces
``job.last_result`` through the same injector, and the injector's content check
is what keeps that idempotent (``test_dashboard_cron_to_chat``'s
``test_dedup_prevents_duplicate_result``).

A result that shows a picture (``![shot](/scratch/shot.png)``) is not left as
written once it is persisted: the slot save copies the picture into the
transcript's attachments directory and commits the stored path into the live
row, and ``append_if_absent`` stores the same rewrite on disk
(:mod:`kiro_crew.chat_attachments`). ``job.last_result`` still names the scratch
path, so the re-surfaced row is compared against a row it does not equal.

Each test drives the real injector against a real ``ConversationLog`` in
``tmp_path`` and the real slot-save row builder (``_build_message_entry``), and
counts the result rows in the live tab and in the transcript.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from image_destination_helpers import md_image_dest

from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.cron import CronJob
from kiro_crew.dashboard.chat_persistence import _build_message_entry
from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard
from kiro_crew.history import ConversationLog
from kiro_crew.session_surface import set_dashboard_surfaced

PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)

_RESULT_HEADER = "# Cron Job Result:"


@pytest.fixture(autouse=True)
def _reset_surface_registry():
    set_dashboard_surfaced(())
    yield
    set_dashboard_surfaced(())


def _state(log: ConversationLog):
    """A dashboard state whose slot mirrors ``_ChatSlot.append``; the log is real."""
    state = MagicMock()
    slots: dict = {}
    state._slots = slots

    def get_or_create_slot(name=None, agent="", origin=""):
        if name not in slots:
            slot = MagicMock()
            slot.key = name
            slot._origin = origin
            slot.linked_session_key = ""
            slot.messages = []
            slot.title = ""

            def append(role, content, cls, ts="", broadcast=True, meta=None, mint_mid=True):
                stored_meta = dict(meta) if isinstance(meta, dict) else {}
                if mint_mid and not stored_meta.get("mid"):
                    stored_meta["mid"] = f"m-{len(slot.messages):016x}"
                msg = {"role": role, "content": content, "cls": cls, "meta": stored_meta}
                slot.messages.append(msg)
                return msg

            slot.append = append
            slots[name] = slot
        return slots[name]

    state.get_or_create_slot = get_or_create_slot
    state.conversation_log = log
    state.push_slots_update = MagicMock()
    return state


def _job(result: str) -> CronJob:
    job = CronJob(id="abc12345", name="daily-shot", message="screenshot the dashboard")
    job.timezone = "UTC"
    job.set_run_result(result)
    return job


def _inject(state, job: CronJob, **kw) -> None:
    kw.setdefault("history", [])
    kw.setdefault("dismissed", [])
    inject_cron_result_to_dashboard(state, job, job.last_result, **kw)


def _slot_save(state, log: ConversationLog, job: CronJob) -> None:
    """What the slot save does to the live window: build each row's entry for its transcript."""
    path = log._path(f"cron:{job.id}")
    for m in state._slots[f"cron-{job.id}"].messages:
        _build_message_entry(m, attachments=(path.parent, path.stem))


def _result_rows(rows) -> list[dict]:
    return [
        r
        for r in rows
        if r.get("role") == "assistant" and str(r.get("content", "")).startswith(_RESULT_HEADER)
    ]


@pytest.fixture()
def picture_result(tmp_path):
    shot = tmp_path / "scratch" / "shot.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(PNG_BYTES)
    return shot, f"Dashboard is green.\n\n![shot]({md_image_dest(shot)})"


@pytest.fixture()
def log(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    return ConversationLog(base_dir=sessions)


def test_to_chat_after_the_tab_saved_adds_no_second_result(log, picture_result):
    """Auto-inject, a slot save, then Open in chat: one result row, live and on disk."""
    shot, result = picture_result
    state = _state(log)
    job = _job(result)

    _inject(state, job)  # the executor's auto-inject at run end
    _slot_save(state, log, job)
    # The save stored the picture and the live row names the copy now.
    assert any(attachments_dir(log._dir, log._path(f"cron:{job.id}").stem).iterdir())

    _inject(state, job, include_prompt=False)  # POST /api/crons/{id}/to-chat

    live = _result_rows(state._slots[f"cron-{job.id}"].messages)
    disk = _result_rows(log.read_messages(f"cron:{job.id}"))
    assert len(live) == 1, f"the tab shows the run's result {len(live)} times"
    assert len(disk) == 1, f"the transcript holds the run's result {len(disk)} times"


def test_to_chat_after_the_scratch_file_is_gone_adds_no_broken_copy(log, picture_result):
    """Later, once the agent's scratch is reclaimed, the extra copy would show a missing file."""
    shot, result = picture_result
    state = _state(log)
    job = _job(result)

    _inject(state, job)
    _slot_save(state, log, job)
    shot.unlink()  # the hourly scratch sweep reclaimed the run's directory

    _inject(state, job, include_prompt=False)

    live = _result_rows(state._slots[f"cron-{job.id}"].messages)
    assert len(live) == 1, f"the tab shows the run's result {len(live)} times"
    assert all(
        str(shot.parent) not in r["content"] for r in live
    ), "a result row names the reclaimed scratch file"


def test_to_chat_on_a_reopened_tab_adds_no_second_result(log, picture_result):
    """A tab hydrated from the transcript (a restart, a reopen) holds the stored path too."""
    shot, result = picture_result
    job = _job(result)
    first = _state(log)
    _inject(first, job)
    _slot_save(first, log, job)

    # The gateway restarted: a fresh tab is hydrated from the transcript.
    state = _state(log)
    _inject(state, job, include_prompt=False, history=list(log.read_messages(f"cron:{job.id}")))

    live = _result_rows(state._slots[f"cron-{job.id}"].messages)
    disk = _result_rows(log.read_messages(f"cron:{job.id}"))
    assert len(live) == 1, f"the tab shows the run's result {len(live)} times"
    assert len(disk) == 1, f"the transcript holds the run's result {len(disk)} times"


def test_two_runs_with_one_picture_name_stay_two_results(log, tmp_path):
    """The dedup still keeps a second run: its stamp differs, whatever its picture is called."""
    shot = tmp_path / "scratch" / "shot.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(PNG_BYTES)
    result = f"Dashboard is green.\n\n![shot]({md_image_dest(shot)})"
    state = _state(log)
    job = _job(result)
    _inject(state, job)
    _slot_save(state, log, job)

    job.set_run_result(result)
    job.last_result_ts += 60.0
    job.last_result_stamp = job._render_run_stamp(job.last_result_ts)
    _inject(state, job)

    assert len(_result_rows(state._slots[f"cron-{job.id}"].messages)) == 2


def test_a_result_without_a_picture_is_still_injected_once(log):
    """The plain case the existing dedup already covers, kept beside the picture cases."""
    state = _state(log)
    job = _job("Dashboard is green.")
    _inject(state, job)
    _slot_save(state, log, job)
    _inject(state, job, include_prompt=False)

    assert len(_result_rows(state._slots[f"cron-{job.id}"].messages)) == 1
    assert len(_result_rows(log.read_messages(f"cron:{job.id}"))) == 1
