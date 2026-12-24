"""The pool scaler when the server or the ``aws`` command line lets it down.

Its working path is in ``test_kirocrew_server_runner_pool_agent`` and
``test_kirocrew_server_lease_cleanup``. Here: an answer it cannot use, a command that
is missing or fails, and a run that goes on after both.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from kiro_crew.kirocrew_server.pools import scaler
from kiro_crew.kirocrew_server.pools.scaler import AsgTarget, Scaler, ScalerError

POOL = "p-" + "a" * 16
TOKEN = "pcs_scale_test"
BUSY = "i-0123456789abcdef0"
RETIRED = "i-0fedcba9876543210"


class _Server:
    """The scale endpoint, answering what the test puts in ``answers``, last one again."""

    def __init__(self) -> None:
        self.answers: list[web.Response] = []
        self.reads = 0
        self.url = ""

    async def scale(self, _request: web.Request) -> web.Response:
        answer = self.answers[min(self.reads, len(self.answers) - 1)]
        self.reads += 1
        return web.Response(status=answer.status, text=answer.text)


def _demand(**fields: Any) -> web.Response:
    return web.json_response(fields)


@pytest_asyncio.fixture
async def server() -> AsyncIterator[_Server]:
    made = _Server()
    app = web.Application()
    app.router.add_get("/runner/v1/pools/{pool}/scale", made.scale)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    made.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    yield made
    await runner.cleanup()


@pytest.fixture
def aws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real ``aws`` program that logs its arguments and fails while ``fail`` exists."""
    program = tmp_path / "aws.py"
    program.write_text(
        "import json, pathlib, sys\n"
        "here = pathlib.Path(__file__).parent\n"
        "with open(here / 'calls', 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if (here / 'fail').exists():\n"
        "    sys.exit((here / 'fail').read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )
    real = asyncio.create_subprocess_exec

    async def spawn(_aws: str, *args: str, **options: Any) -> Any:
        return await real(sys.executable, str(program), *args, **options)

    monkeypatch.setattr(scaler.shutil, "which", lambda _name: "aws")
    monkeypatch.setattr(scaler.asyncio, "create_subprocess_exec", spawn)
    return tmp_path


def _calls(folder: Path) -> list[list[str]]:
    path = folder / "calls"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (web.Response(status=401), "refused the scale token"),
        (web.Response(status=503), "answered 503"),
        (web.Response(text="[]"), "malformed"),
        (web.Response(text='{"desired_runners": "2"}'), "malformed"),
    ],
)
async def test_an_answer_it_cannot_use_changes_nothing(
    server: _Server, answer: web.Response, said: str
) -> None:
    server.answers = [answer]
    applied: list[int] = []

    async def apply(count: int) -> None:
        applied.append(count)

    made = Scaler(server=server.url, pool_id=POOL, token=TOKEN, apply=apply)
    async with aiohttp.ClientSession() as http:
        with pytest.raises(ScalerError, match=said) as raised:
            await made.tick(http)
    assert applied == [] and made.applied is None
    assert TOKEN not in str(raised.value) and TOKEN not in repr(made)


@pytest.mark.asyncio
async def test_a_count_the_platform_refused_is_asked_for_again(server: _Server, aws: Path) -> None:
    server.answers = [_demand(desired_runners=2)]

    async def apply(count: int) -> None:
        await scaler.set_ecs_count("runners", "pool", count)

    made = Scaler(server=server.url, pool_id=POOL, token=TOKEN, apply=apply)
    (aws / "fail").write_text("first line\nAccessDenied: not allowed", encoding="utf-8")
    async with aiohttp.ClientSession() as http:
        with pytest.raises(ScalerError, match="ecs update-service failed: AccessDenied"):
            await made.tick(http)
        (aws / "fail").unlink()
        await made.tick(http)
        await made.tick(http)
    # The refused count was tried again; the accepted one was not.
    assert [c[c.index("--desired-count") + 1] for c in _calls(aws)] == ["2", "2"]


@pytest.mark.asyncio
async def test_without_the_aws_command_line_it_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scaler.shutil, "which", lambda _name: None)
    with pytest.raises(ScalerError, match="aws command line is not installed"):
        await scaler.set_asg_capacity("runners", 1)


@pytest.mark.asyncio
async def test_a_busy_instance_is_protected_before_the_group_shrinks(aws: Path) -> None:
    target = AsgTarget("runners")
    await target.apply({"desired_runners": 1, "protected_names": [BUSY, "laptop", 7]})
    await target.apply({"desired_runners": 0, "protected_names": None})
    assert [(c[1], c[-3]) for c in _calls(aws)] == [
        ("set-instance-protection", "--protected-from-scale-in"),
        ("set-desired-capacity", "1"),
        ("set-desired-capacity", "0"),
        ("set-instance-protection", "--no-protected-from-scale-in"),
    ]
    assert all("laptop" not in call for call in _calls(aws))


@pytest.mark.asyncio
async def test_a_retired_instance_that_would_not_end_is_ended_on_a_later_read(
    aws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = AsgTarget("runners")
    demand = {"desired_runners": 1, "retired_names": [RETIRED]}
    ended: list[str] = []
    refuse = [True]

    async def terminate(_group: str, instance: str) -> None:
        ended.append(instance)
        if refuse.pop() if refuse else False:
            raise ScalerError("throttled")

    monkeypatch.setattr(scaler, "terminate_instance", terminate)
    await target.apply(demand)
    # One instance that would not end does not stop the group from being sized.
    assert target.terminated == set()
    assert _calls(aws)[-1][1] == "set-desired-capacity"
    await target.apply(demand)
    await target.apply(demand)
    assert ended == [RETIRED, RETIRED] and target.terminated == {RETIRED}


def test_it_goes_on_reading_after_a_server_that_was_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcomes: list[Any] = [
        aiohttp.ClientConnectionError("refused"),
        asyncio.TimeoutError(),
        ScalerError("the scale endpoint answered 503"),
        2,
    ]
    waits: list[float] = []

    class Stop(Exception):
        pass

    async def tick(_self: Scaler, _http: aiohttp.ClientSession) -> int:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return int(outcome)

    async def pause(seconds: float) -> None:
        waits.append(seconds)
        if not outcomes:
            raise Stop

    monkeypatch.setattr(Scaler, "tick", tick)
    monkeypatch.setattr(scaler, "_pause", pause)
    base = ["--server", "https://crews.example", "--pool", POOL, "--token", TOKEN]
    with pytest.raises(Stop):
        scaler.main([*base, "--interval", "5"])
    assert outcomes == [] and waits == [5.0] * 4

    outcomes = [ScalerError("the scale endpoint answered 503"), 1]
    assert scaler.main([*base, "--once"]) == 1
    assert scaler.main([*base, "--once", "--ecs-cluster", "c", "--ecs-service", "s"]) == 0


@pytest.mark.parametrize(
    "extra",
    [
        ["--pool", "nope"],
        ["--interval", "1"],
        ["--asg", "g", "--ecs-cluster", "c", "--ecs-service", "s"],
    ],
)
def test_settings_that_cannot_work_are_refused_before_anything_runs(
    extra: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["--server", "https://crews.example", "--pool", POOL, "--token", TOKEN]
    assert scaler.main([*base, *extra]) == scaler.EXIT_USAGE
    assert extra[0] in capsys.readouterr().err
