# SPDX-License-Identifier: Apache-2.0
"""What a wake answers for each state of the Bot roster at each of its three reads.

A 404 or a 409 about the Bot is a fact read from the settings files. While they cannot be
read, the answer is ``503 instance_unavailable``, nothing waits and the key runs again.
"""

from __future__ import annotations

from typing import Any, Callable

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from aiohttp import web
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_owner_bot_wake import BOT, _edit_config, _ends

from conftest import requires_symlinks
from kiro_crew import members
from kiro_crew.config.loader import _invalidate_config_cache, config_path
from kiro_crew.dashboard import crew_api_owner_bot_config as bot_config
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard.handlers import members as m

#: The data home, the route and a recorded dispatch, as the wake's own tests use them.
world = wake_tests.world


def _write(text: str) -> None:
    config_path().write_text(text, encoding="utf-8")
    _invalidate_config_cache()


def _gone() -> None:
    _edit_config(lambda agents: agents.pop(BOT))


def _changed() -> None:
    _edit_config(lambda agents: agents[BOT].update(approval_mode=""))


def _unreadable() -> None:
    _write('{"agents": {')


def _target_gone() -> None:
    """The settings file is a link, and what it names is away."""
    config_path().unlink()
    config_path().symlink_to(config_path().with_name("away.json"))
    _invalidate_config_cache()


def _before(monkeypatch: Any, read: str, change: Callable[[], None]) -> None:
    """Run *change* once, just before the wake's *read* of the roster."""
    if read == "first":
        change()
        return
    if read == "open":
        budget = owner_wake._over_budget
        monkeypatch.setattr(owner_wake, "_over_budget", lambda *args: (change(), budget(*args))[1])
        return
    keep_first = owner_wake.idempotency.keep_first

    async def keep(request: Any) -> None:
        await keep_first(request)
        change()

    monkeypatch.setattr(owner_wake.idempotency, "keep_first", keep)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("read", "change", "answer"),
    [
        ("first", None, (202, None)),
        ("first", _gone, (404, "not_found")),
        ("first", _changed, (409, "approval_mode_unset")),
        ("first", _unreadable, (503, "instance_unavailable")),
        pytest.param("first", _target_gone, (503, "instance_unavailable"), marks=requires_symlinks),
        ("open", None, (202, None)),
        ("open", _gone, (404, "not_found")),
        ("open", _changed, (409, "changed_since_apply")),
        ("open", _unreadable, (503, "instance_unavailable")),
        pytest.param("open", _target_gone, (503, "instance_unavailable"), marks=requires_symlinks),
        ("admission", None, (202, None)),
        ("admission", _gone, (409, "changed_since_apply")),
        ("admission", _changed, (409, "changed_since_apply")),
        ("admission", _unreadable, (503, "instance_unavailable")),
        pytest.param(
            "admission", _target_gone, (503, "instance_unavailable"), marks=requires_symlinks
        ),
    ],
)
async def test_the_answer_for_each_roster_at_each_read(
    world, monkeypatch, read, change, answer
) -> None:
    _before(monkeypatch, read, change or (lambda: None))
    status, body, _ = await world.wake()
    assert (status, body.get("error", {}).get("code")) == answer
    if status == 202:
        await world.started()
    else:
        assert world.turns == [] and world.waiting == [] and _ends() == []


@pytest.mark.asyncio
async def test_a_load_that_fails_is_503(world, monkeypatch) -> None:
    def fail() -> None:
        raise OSError("the settings file is locked")

    monkeypatch.setattr(owner_wake, "_load_config", fail, raising=False)
    monkeypatch.setattr(bot_config, "_load_config", fail)
    status, body, _ = await world.wake()
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True], ids=["reads-as-404", "reads-as-409"])
async def test_a_file_unreadable_only_while_the_chat_opens_refuses_nothing(
    world, monkeypatch, bound
) -> None:
    """The file is whole again right after: the Bot is there, so its wake runs."""
    if bound:
        await world.open()
    opens, reads, answers = m.open_member_thread, members.read_dm_binding, []
    whole = config_path().read_text(encoding="utf-8")

    def repaired_first(slug: str) -> Any:
        _write(whole)
        return reads(slug)

    async def opened_in_between(*args: Any, **kwargs: Any) -> Any:
        if bound:
            # Whole again after the open looked for the Bot, before it reads the binding.
            monkeypatch.setattr(members, "read_dm_binding", repaired_first)
        if not answers:
            _unreadable()
        answers.append(await opens(*args, **kwargs))
        _write(whole)
        return answers[-1]

    monkeypatch.setattr(m, "open_member_thread", opened_in_between)
    assert (await world.wake())[0] == 202
    assert [a.status for a in answers] == [409 if bound else 404, 200]
    await world.started()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["unreadable", "refused"])
async def test_a_file_unreadable_at_the_second_open_is_503(world, monkeypatch, first) -> None:
    """The refusal of the last open is no fact about the Bot either."""
    opens, answers = m.open_member_thread, []
    whole = config_path().read_text(encoding="utf-8")

    async def opened(*args: Any, **kwargs: Any) -> Any:
        if not answers and first == "refused":
            answers.append(web.json_response({"code": "member_binding_missing"}, status=409))
            return answers[-1]
        _unreadable()
        answers.append(await opens(*args, **kwargs))
        if len(answers) == 1:
            _write(whole)
        return answers[-1]

    monkeypatch.setattr(m, "open_member_thread", opened)
    status, body, _ = await world.wake()
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert [a.status for a in answers] == [404 if first == "unreadable" else 409, 404]
    assert world.turns == [] and world.waiting == [] and _ends() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["first", "open", "admission"])
async def test_the_same_key_runs_once_the_file_is_repaired(world, monkeypatch, read) -> None:
    whole, key = config_path().read_text(encoding="utf-8"), {"Idempotency-Key": "wake-roster-1"}
    with monkeypatch.context() as patch:
        _before(patch, read, _unreadable)
        assert (await world.wake(headers=key))[0] == 503
    _write(whole)
    assert (await world.wake(headers=key))[0] == 202
    await world.started()
