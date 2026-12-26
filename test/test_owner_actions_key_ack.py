"""Acknowledging the pods' Kiro API key for an attached host, on the page and as an action.

What is pinned: while pods sign in with the key saved for them, an attach answers the
longer sentence first, and records ``key_acknowledged`` only when the page echoes that
sentence word for word (or a card or channel carried it) and the owner's own answer did;
a grant or a mode never records it; an attach under another mode never has it, and a
plain check never sets it. ``host.check`` with ``acknowledged: true`` answers the sentence
first, records it once echoed, and is refused while pods do not use the key and for an
answer that was not the owner's.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest
from test_hosts_attach_routes import _attach_body, _call, world  # noqa: F401

from kiro_crew.apps import host_pods_key as hpk
from kiro_crew.cloud.attach_engine import ATTACH_KEY_NOTICE_ID as KEY_ID
from kiro_crew.cloud.attach_engine import attach_notice
from kiro_crew.dashboard import handlers_hosts_attach as routes
from kiro_crew.owner_actions import executor
from kiro_crew.owner_actions import kinds_hosts as kh
from kiro_crew.owner_actions.model import Actor

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

APP = "fleet-app"
LONG = attach_notice("fakeuser", key=True)
SHORT = attach_notice("fakeuser", key=False)


@pytest.fixture()
def key_mode(monkeypatch: pytest.MonkeyPatch) -> dict:
    mode = {"on": True}
    monkeypatch.setattr(hpk, "pods_use_key", lambda: mode["on"])
    return mode


def _record(world: Any, job_id: str) -> dict:  # noqa: F811
    return world.state.cloud_launch_store.get(job_id).attach


async def _attach(world: Any, **body: Any) -> tuple[int, dict]:  # noqa: F811
    return await _call(world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(**body))


@pytest.mark.asyncio
async def test_an_attach_answers_the_key_sentence_first_while_pods_use_the_key(
    world, key_mode  # noqa: F811
) -> None:
    status, body = await _attach(world)
    assert status == 400 and body["notice"] == LONG
    key_mode["on"] = False
    status, body = await _attach(world)
    assert status == 400 and body["notice"] == SHORT


@pytest.mark.asyncio
async def test_a_page_attach_records_the_key_only_with_the_sentence_echoed(
    world, key_mode  # noqa: F811
) -> None:
    status, plain = await _attach(world, acknowledged=True)
    assert status == 201 and plain["key_acknowledged"] is False
    assert _record(world, plain["job_id"])["key_acknowledged"] is False
    assert plain["host"]["attach"]["key_acknowledged"] is False
    status, echoed = await _attach(
        world, acknowledged=True, notice_id=KEY_ID, destination="other@other.example.test"
    )
    assert status == 201 and echoed["key_acknowledged"] is True
    assert _record(world, echoed["job_id"])["key_acknowledged"] is True


@pytest.mark.asyncio
async def test_an_attach_under_another_mode_never_records_the_key(
    world, key_mode  # noqa: F811
) -> None:
    key_mode["on"] = False
    status, body = await _attach(world, acknowledged=True, notice_id=KEY_ID)
    assert status == 201 and body["key_acknowledged"] is False
    key_mode["on"] = True
    job_id = body["job_id"]
    status, checked = await _call(
        world, "owner", "POST", f"{routes.ATTACHED_PATH}/{job_id}/check", {"app": APP}
    )
    assert status == 200 and _record(world, job_id)["key_acknowledged"] is False


@pytest.mark.parametrize(
    "via,recorded",
    [
        ("card", True),
        ("channel:slack", True),
        ("mode:trust", True),
        ("mode:yolo", True),
        ("grant:g1", False),
        ("tool", False),
    ],
)
@pytest.mark.asyncio
async def test_only_an_answer_to_the_attach_records_the_key(
    world, key_mode, via, recorded  # noqa: F811
) -> None:
    body = _attach_body(acknowledged=True, notice_id=KEY_ID)
    body.pop("page_app")
    # The machine owner's own answer, or a mode's on their own turn.
    actor = Actor(via=via, host_owner=True, app=APP, tool="t")
    status, answer = await executor.perform(world.state, "host.attach", body, actor)
    assert status == 201 and answer["key_acknowledged"] is recorded
    assert ("owner_must_read" in answer) is False


@pytest.mark.asyncio
async def test_an_acknowledged_check_answers_the_sentence_then_records_it(
    world, key_mode  # noqa: F811
) -> None:
    status, body = await _attach(world, acknowledged=True)
    job_id = body["job_id"]
    path = f"{routes.ATTACHED_PATH}/{job_id}/check"
    status, first = await _call(world, "owner", "POST", path, {"app": APP, "acknowledged": True})
    assert status == 400 and first["code"] == kh.NOT_ACKNOWLEDGED and first["notice"] == LONG
    assert _record(world, job_id)["key_acknowledged"] is False
    status, done = await _call(
        world, "owner", "POST", path, {"app": APP, "acknowledged": True, "notice_id": KEY_ID}
    )
    assert status == 200 and _record(world, job_id)["key_acknowledged"] is True
    assert done["host"]["attach"]["key_acknowledged"] is True


@pytest.mark.asyncio
async def test_an_acknowledged_check_is_refused_without_the_key_or_the_owner(
    world, key_mode  # noqa: F811
) -> None:
    status, body = await _attach(world, acknowledged=True)
    job_id = body["job_id"]
    ask = {"app": APP, "job_id": job_id, "acknowledged": True, "notice_id": KEY_ID}
    status, answer = await executor.perform(
        world.state, "host.check", ask, Actor(via="grant:g1", app=APP, tool="t")
    )
    assert status == 403 and answer["code"] == kh.OWNER_MUST_READ
    key_mode["on"] = False
    status, answer = await executor.perform(
        world.state, "host.check", ask, Actor(via="card", app=APP, tool="t")
    )
    assert status == 409 and answer["code"] == kh.KEY_NOT_USED
    assert _record(world, job_id)["key_acknowledged"] is False


# ── the sentence by its id, in any language ──

ZH = "那里的 pod 以 fakeuser 身份运行，可以读取和修改该用户的文件，并会收到 pod 的 Kiro API 密钥。"


@pytest.mark.asyncio
async def test_an_attach_answers_the_sentence_with_its_id_and_its_values(
    world, key_mode  # noqa: F811
) -> None:
    status, body = await _attach(world)
    assert status == 400 and body["notice_id"] == KEY_ID and body["notice"] == LONG
    assert body["notice_params"] == {"user": "fakeuser"}
    key_mode["on"] = False
    status, body = await _attach(world)
    assert body["notice_id"] == "attach_notice" and body["notice"] == SHORT


@pytest.mark.parametrize(
    ("echo", "recorded"),
    [
        ({"notice_id": KEY_ID, "notice": ZH}, True),
        ({"notice_id": KEY_ID}, True),
        ({"notice_id": "attach_notice", "notice": LONG}, False),
        ({"notice": LONG}, False),
        ({"notice_id": "other", "notice": LONG}, False),
    ],
    ids=["translated", "id only", "the other id", "english without id", "unknown id"],
)
@pytest.mark.asyncio
async def test_the_key_is_acknowledged_by_the_sentences_id_never_its_words(
    world, key_mode, echo: dict, recorded: bool  # noqa: F811
) -> None:
    status, body = await _attach(world, acknowledged=True, **echo)
    assert status == 201 and body["key_acknowledged"] is recorded
    job_id = body["job_id"]
    path = f"{routes.ATTACHED_PATH}/{job_id}/check"
    status, checked = await _call(
        world, "owner", "POST", path, {"app": APP, "acknowledged": True, **echo}
    )
    if recorded:
        assert status == 200 and _record(world, job_id)["key_acknowledged"] is True
    else:
        assert status == 400 and checked["code"] == kh.NOT_ACKNOWLEDGED
        assert checked["notice_id"] == KEY_ID and checked["notice_params"] == {"user": "fakeuser"}
        assert _record(world, job_id)["key_acknowledged"] is False
