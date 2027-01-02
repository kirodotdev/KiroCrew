"""Jev loopback -> real gate -> real worker-thread context assembly.

Only the remote endpoint is substituted. Sampling, request mapping, response
validation, skill loading and the final message all run through production code.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew import platform_log_append
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.decisions import gate, log
from kiro_crew.decisions.points import skills_select, work_size
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

#: Provider timeout and outer-wait ceiling used in tests against the loopback
#: TestServer.  The loopback call itself takes under 1 ms; 30 s is a
#: scheduling-latency ceiling, not a call measurement.  Both values are
#: identical so the outer thread wait (``future.result(timeout=_TEST_TIMEOUT_S)``,
#: which ``selected_skills`` derives from ``timeout_secs + WAIT_MARGIN_SECS``,
#: normally capped at ``MAX_WAIT_SECS = 10 s``) and the inner gate budgets
#: (``asyncio.wait_for`` + ``asyncio.timeout`` in ``SystemOneProvider.ask``)
#: share the same ceiling.  30 s is below half of the suite's ``--timeout=120``,
#: so a genuine hang still fails the test rather than the suite.
_TEST_TIMEOUT_MS = 30_000
_TEST_TIMEOUT_S = _TEST_TIMEOUT_MS / 1000.0


@pytest.fixture(autouse=True)
def _generous_append_deadline(_floor_monkeypatch):
    """Take the production append and provider deadlines off the critical path.

    The assertions read the gate's CALL row back off the day-file once
    ``build_message`` returns. That row is appended off-loop under
    ``gate._LOG_BUDGET_SECS`` (50 ms), and a caller that asks for no receipt
    returns when the budget expires while the shielded write lands later -- the
    product's contract. Left in place, the test also asserts that a new-file
    append beats 50 ms on the host, which the Windows shard intermittently does
    not. ``platform_log_append._APPEND_TIMEOUT_SECONDS`` is the next budget on
    the same path. The outcome row is appended synchronously by
    ``skills_select`` and carries no budget.

    ``provider.timeout_ms`` drives two inner budgets: ``SystemOneProvider.ask``
    wraps the HTTP call in ``asyncio.timeout(seconds)`` where
    ``seconds = timeout_ms / 1000``, and the gate wraps ``oracle.ask`` in
    ``asyncio.wait_for(call, timeout=timeout_secs(cfg))`` where ``timeout_secs``
    reads the same ``timeout_ms`` (the endpoint lane has no ``timeout_window``
    clamping).  The outer budget is ``skills_select._wait_budget()`` →
    ``future.result(timeout=wait)``; it derives from ``timeout_secs +
    WAIT_MARGIN_SECS`` but is normally capped at ``MAX_WAIT_SECS = 10 s``.  On
    a loaded xdist shard the event loop may be mid-task when the
    ``select_skills`` coroutine is scheduled via ``run_coroutine_threadsafe``,
    letting any of the three deadlines expire before the loopback server is
    reached.  The gate returns ``None`` and no receipt is appended, causing
    ``assert len(received) == requests`` to fail.  The loopback server answers
    in under 1 ms; only scheduling latency makes the deadline the boundary.
    Raised, not removed: a genuinely stuck provider still fails inside the
    suite's ``--timeout``.
    """
    _floor_monkeypatch.setattr(platform_log_append, "_APPEND_TIMEOUT_SECONDS", 10.0)
    _floor_monkeypatch.setattr(gate, "_LOG_BUDGET_SECS", 20.0)
    _floor_monkeypatch.setattr(skills_select, "MAX_WAIT_SECS", _TEST_TIMEOUT_S)


@pytest.fixture(autouse=True)
def _only_skills_select(_floor_monkeypatch):
    """The same message asks ``work.size`` too: off here, so every request is this point's."""
    _floor_monkeypatch.setattr(work_size, "estimate", lambda *_args, **_kwargs: None)


@pytest.fixture(autouse=True)
def _provider_http_stack_imported():
    """Import the provider's HTTP stack before the timed ask, not inside its 2 s budget."""
    import h2  # noqa: F401
    import httpcore  # noqa: F401
    import httpx  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "enabled,bucket,choice,expected,requests",
    [
        (True, 100, "semantic", "semantic", 1),
        (True, 100, "/no skill applies", None, 1),
        (True, 100, "unoffered", "lexical", 1),
        (False, 100, "semantic", "lexical", 0),
        (True, 0, "semantic", "lexical", 0),
    ],
)
async def test_jev_response_reaches_the_assembled_message(
    tmp_path, monkeypatch, enabled, bucket, choice, expected, requests
):
    received = []

    async def judge(request):
        received.append(await request.json())
        return web.json_response(
            {
                "answers": {
                    "pick": {"type": "choice", "choice": choice, "probabilities": {choice: 0.9}}
                }
            }
        )

    app = web.Application()
    app.router.add_post("/judge", judge)
    async with TestServer(app) as server:
        cfg = KiroCrewConfig.load()
        cfg.skills.max_triggered = 2
        # Consent is the keystone, not the config: written where the gate reads it.
        keystone = tmp_path / "decisions_consent.json"
        keystone.write_text(
            json.dumps({"enabled": enabled, "endpoint": str(server.make_url("/judge"))}),
            encoding="utf-8",
        )
        monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: keystone)
        cfg.decisions = DecisionsConfig(
            bucket=bucket,
            provider=DecisionProviderConfig(
                endpoint=str(server.make_url("/judge")),
                api_key="secret://TYPESAFE_API_KEY",
                timeout_ms=_TEST_TIMEOUT_MS,
            ),
        )
        monkeypatch.setattr(live, "snapshot", lambda: cfg)
        # The vault is the only key source; the loopback judge accepts any bearer.
        import kiro_crew.secrets.vault as vault_mod

        class _Value:
            def reveal(self):
                return "loopback-test-key"

        class _Vault:
            def __init__(self, *_a, **_k):
                pass

            def get(self, name):
                return _Value() if name == "TYPESAFE_API_KEY" else None

        monkeypatch.setattr(vault_mod, "SecretVault", _Vault)
        # The configured home is the append helper's anchor and must exist; only
        # the `decisions/` directory under it is created on first write.
        (tmp_path / "data").mkdir()
        monkeypatch.setattr(log, "config_dir", lambda: tmp_path / "data")
        root = tmp_path / "skills"
        for key, triggers in [("lexical", "zebra"), ("semantic", "invoice")]:
            directory = root / key
            directory.mkdir(parents=True)
            (directory / "SKILL.md").write_text(
                f"---\nname: {key}\ndescription: {key} help\ntriggers: {triggers}\n---\n"
                f"{key} instructions\n",
                encoding="utf-8",
            )
        builder = ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "workspace"),
            skills=SkillsLoader(skills_path=root, install_builtins=False, config=cfg),
            lessons=LessonStore(base_dir=tmp_path),
        )
        message, _ = await asyncio.to_thread(
            builder.build_message, "zebra please", False, "loopback-session"
        )

    assert len(received) == requests
    for key in ("lexical", "semantic"):
        assert (f"[Skill: {key}]" in message) is (key == expected)
    if received:
        assert received[0]["model"] == cfg.decisions.provider.model
        assert received[0]["state"]["message"] == "zebra please"
        assert set(received[0]["questions"]["pick"]["criteria"]) == {
            "lexical",
            "semantic",
            "/no skill applies",
        }
        files = list((tmp_path / "data" / "decisions").glob("*.jsonl"))
        assert len(files) == 1
        rows = [
            json.loads(line)
            for line in files[0].read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert [row["point"] for row in rows] == ["skills.select"] * len(rows)
        # The CALL row is the gate's: one per decision asked, carrying the
        # error category when there was one. Identified by the field only it has
        # -- the outcome row carries `baseline`, this one carries `candidates`
        # without it.
        asked = [row for row in rows if "candidates" in row and "baseline" not in row]
        assert len(asked) == 1
        assert asked[0]["error"] == ("invalid-result" if choice == "unoffered" else None)
        assert asked[0]["candidates"] == 2
        # The OUTCOME row is the point's, and exists only where an answer did:
        # an `agree` against an answer that never arrived compares one arm with
        # nothing.
        outcome = [row for row in rows if "baseline" in row]
        if choice == "unoffered":
            assert outcome == []
        else:
            assert len(outcome) == 1
            assert outcome[0]["baseline"] == ["lexical"], "what word overlap would have injected"
            assert outcome[0]["jev"] == ([] if expected is None else [expected])
            assert outcome[0]["agree"] is (expected == "lexical")
            assert outcome[0]["turn_id"] == asked[0]["turn_id"]
        assert "zebra please" not in json.dumps(rows)
    else:
        assert not (tmp_path / "data" / "decisions").exists()
