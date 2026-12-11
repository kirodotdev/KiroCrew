"""An app's cron owns the chats it opened by app and job name, not by job id.

A restored host's app install gives the same job a new id. A chat it opened before the
move records the app and job, so the cron still reaches it there. A chat stamped with the
job's id keeps working only on the host that opened it. A cron no app owns keeps today's
``cron:<job id>`` key.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard.handlers import _shared

_APP_IDENTITY = "cron:app:tracker/coordinator"


def _job(job_id: str, name: str, created_by: str) -> SimpleNamespace:
    return SimpleNamespace(id=job_id, name=name, created_by=created_by)


#: The restored host: the app's job under the id this host's install gave it, another
#: app's job of the same name, and a job no app owns.
_JOBS = [
    _job("cccc3333", "coordinator", "app:tracker"),
    _job("dddd4444", "coordinator", "app:other"),
    _job("bbbb2222", "nightly", "U123"),
]


class _Crons:
    def list_jobs(self, include_disabled: bool = False) -> list[SimpleNamespace]:
        assert include_disabled
        return list(_JOBS)


class _Log:
    def __init__(self, metas: dict[str, dict]) -> None:
        self.metas = metas

    def has_log(self, key: str) -> bool:
        return key in self.metas

    def get_metadata(self, key: str) -> dict:
        return self.metas[key]


def _transcript_key(slot_key: str) -> str:
    from kiro_crew.dashboard.chat_utils import slot_transcript_key

    return slot_transcript_key(slot_key)


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    events: list[dict] = []
    _floor_monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: events.append(kw))
    )
    return events


async def _refusal(state, slot: str, cron_key: str) -> web.Response | None:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", "/api/chat", app=app, headers={"X-Session-Key": cron_key})
    req["internal_auth"] = True
    req["peer_verified"] = True
    refusal, _, _ = await _shared.cron_creator_admission(req, state, slot, cron_key)
    return refusal


def _persisted(created_by: str) -> SimpleNamespace:
    log = _Log({_transcript_key("coordinator-chat"): {"created_by": created_by}})
    return SimpleNamespace(_slots={}, conversation_log=log, crons=_Crons())


def _live(created_by: str) -> SimpleNamespace:
    slot = SimpleNamespace(_created_by=created_by)
    return SimpleNamespace(_slots={"coordinator-chat": slot}, conversation_log=None, crons=_Crons())


@pytest.mark.asyncio
@pytest.mark.parametrize("state_of", [_persisted, _live], ids=["persisted", "live"])
async def test_a_restored_app_cron_reaches_the_chat_its_app_job_opened(state_of):
    assert await _refusal(state_of(_APP_IDENTITY), "coordinator-chat", "cron:cccc3333") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("state_of", [_persisted, _live], ids=["persisted", "live"])
async def test_another_apps_job_of_the_same_name_is_refused(state_of, audit):
    resp = await _refusal(state_of(_APP_IDENTITY), "coordinator-chat", "cron:dddd4444")

    assert resp is not None and resp.status == 403
    assert json.loads(resp.body)["code"] == "not_creator"


@pytest.mark.asyncio
async def test_an_app_chat_stamped_with_its_jobs_id_before_this_change_still_admits():
    """A host that never restored keeps its chats' ``cron:<id>``: the same job matches it."""
    assert await _refusal(_persisted("cron:cccc3333"), "coordinator-chat", "cron:cccc3333") is None


@pytest.mark.asyncio
async def test_a_non_app_cron_is_unchanged(audit):
    state = _persisted("cron:bbbb2222")
    assert await _refusal(state, "coordinator-chat", "cron:bbbb2222") is None
    assert _shared.cron_creator_stamp(state, "cron:bbbb2222") == "cron:bbbb2222"

    resp = await _refusal(_persisted(_APP_IDENTITY), "coordinator-chat", "cron:bbbb2222")
    assert resp is not None and resp.status == 403


def test_a_slot_an_app_job_opens_records_the_app_and_job():
    state = SimpleNamespace(crons=_Crons())
    assert _shared.cron_creator_stamp(state, "cron:cccc3333") == _APP_IDENTITY
    # A run's longer key keeps its own spelling, and an unknown job its key.
    assert _shared.cron_creator_stamp(state, "cron:cccc3333:abcd1234") == "cron:cccc3333:abcd1234"
    assert _shared.cron_creator_stamp(state, "cron:eeee5555") == "cron:eeee5555"


def test_an_app_jobs_chat_still_reads_as_started_by_that_schedule():
    from kiro_crew.shared_crew.trigger import trigger_of

    trigger = trigger_of(created_by=_APP_IDENTITY, origin="cron")
    assert trigger is not None
    assert (trigger.kind, trigger.name) == ("scheduled", "coordinator")


def test_a_person_only_route_admits_the_app_job_on_its_own_chat():
    from kiro_crew.dashboard import sandboxed_internal_caller as sic

    state = SimpleNamespace(crons=_Crons())
    slot = SimpleNamespace(_created_by=_APP_IDENTITY)
    assert sic._cron_opened("cron:cccc3333", slot, state)
    assert not sic._cron_opened("cron:dddd4444", slot, state)


def _stored_job(created_by: str):
    from kiro_crew.cron_service.model import CronJob

    return CronJob(id="cccc3333", name="coordinator", message="tick", created_by=created_by)


def test_renaming_an_app_schedule_is_refused_and_leaves_it_unchanged():
    from kiro_crew.cron_service.fields import apply_job_update

    job = _stored_job("app:tracker")
    with pytest.raises(ValueError, match="belongs to an app"):
        apply_job_update(job, {"name": "renamed", "message": "new"}, None)
    assert (job.name, job.message) == ("coordinator", "tick")
    # Resending its own name is not a rename.
    apply_job_update(job, {"name": "coordinator", "message": "new"}, None)
    assert job.message == "new"


def test_resending_an_app_schedules_name_in_its_cleaned_up_spelling_is_not_a_rename():
    """The dashboard form cleans a name before saving, so its own name may come back so."""
    from kiro_crew.cron_service.fields import apply_job_update
    from kiro_crew.validation import sanitize_string

    job = _stored_job("app:tracker")
    job.name = "coordinator\u200b"
    assert sanitize_string(job.name) == "coordinator"

    apply_job_update(job, {"name": sanitize_string(job.name), "message": "new"}, None)

    assert job.message == "new"
    # The stored name is the identity its chats record, so the save keeps it as it was.
    assert job.name == "coordinator\u200b"
    # Nor can the reverse spelling slip a new name past the refusal.
    plain = _stored_job("app:tracker")
    apply_job_update(plain, {"name": "coordinator\u200b"}, None)
    assert plain.name == "coordinator"


def test_app_cron_creator_names_only_an_app_job():
    from kiro_crew.cron_service.identity import app_cron_creator

    assert app_cron_creator("app:tracker", "coordinator") == _APP_IDENTITY
    assert app_cron_creator("U123", "coordinator") == ""
    assert app_cron_creator("app:", "coordinator") == ""
    assert app_cron_creator("app:tracker", "") == ""


def test_a_schedule_no_app_owns_still_renames():
    from kiro_crew.cron_service.fields import apply_job_update

    job = _stored_job("U123")
    apply_job_update(job, {"name": "renamed"}, None)
    assert job.name == "renamed"
