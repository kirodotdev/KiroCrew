"""Drive the REAL pinned KAS engine through Crew's own ACP client, against the fake.

Usage: ``drive_kas.py kas <root>``, the argv contract of
``real_adapters/harness_probe/drive.py`` (whose sandbox stand-in this reuses), run
by ``test_kas_real_engine.py`` in a fresh environment whose ``HOME``,
``KIROCREW_HOME``, ``KIRO_HOME`` and ``TMPDIR`` all sit under *root*, with
``KIROCREW_KAS_REAL_ENGINE_ROOT`` naming an engines root that holds the pin.

In order, before anything is written: refuse a real home, install the Python
loopback guard. Then: start the fake service, seed the placeholder sign-in into the
empty data home, write the wrapper engine root, run one turn, and write
``<root>/out.json`` with what came back and what the fake recorded.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent / "real_adapters" / "harness_probe"))
sys.path.append(str(HERE.parent))  # test/, for real_data_home

import py_guard  # noqa: E402
from real_data_home import refuse_outside_root  # noqa: E402

ROOT = Path(sys.argv[2]).resolve()
LOGS = ROOT / "logs"
WORK = ROOT / "work"
NET_NODE = LOGS / "net-node.jsonl"
NET_PY = LOGS / "net-py.jsonl"
PROMPT = "KAS-E2E say hi."
REPLY = "Hello from the loopback fake."
#: Turn one of the ``load`` scenario; its words must come back in turn two's request.
LOAD_FIRST = "KAS-E2E load: remember the word heliotrope-7."
TURN_S = float(os.environ.get("KAS_E2E_TURN_S", "120"))
#: Bounds on one engine step (spawn, a session's create or load) and on its kill.
STEP_S = 180.0
KILL_S = 60.0
#: ``plain`` (one turn, no user config), ``stdio-env`` (scenario_env.py),
#: ``load`` (turn one, a session load in a new engine, then the stdio-env turn),
#: ``registry`` (registry mode, scenario_registry.py),
#: ``oauth`` (a remote server's sign-in, scenario_oauth.py), or
#: ``question`` (a remote server asks two chats at once, scenario_question.py).
SCENARIO = os.environ.get("KAS_E2E_SCENARIO", "plain")


def refuse_a_real_home() -> None:
    kiro_home = os.environ.get("KIRO_HOME", "")
    if not kiro_home or not Path(kiro_home).resolve().is_relative_to(ROOT):
        raise RuntimeError(f"KIRO_HOME ({kiro_home or 'unset'}) is not inside the root {ROOT}")
    refuse_outside_root(
        ROOT,
        LOGS,
        WORK,
        ROOT / "engine-wrap",
        ROOT / "out.json",
        ROOT / "tls" / "registry-cert.pem",
        ROOT / "tls" / "registry-key.pem",
        Path(os.environ["KIRO_HOME"]) / "settings" / "mcp.json",
    )


def tools_lists(name: str) -> int:
    """How many ``tools/list`` replies server *name* has written to the engine so far."""
    log = LOGS / f"{name}.jsonl"
    return log.read_text(encoding="utf-8").count('"ev": "listed"') if log.exists() else 0


async def _until(check) -> bool:
    """Whether *check* turns true within the fallback bound."""
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

    try:
        await async_wait_until(check, timeout=FALLBACK_TIMEOUT_SECS, off_loop=True)
    except AssertionError:
        return False
    return True


async def wait_for_server(name: str, seen: int = 0) -> bool:
    """Until server *name* answers a ``tools/list`` past the *seen* earlier ones."""
    return await _until(lambda: tools_lists(name) > seen)


async def _prompt(handle, prompt: str, seen: dict, prefix: str = "") -> None:
    """One turn on *handle*; its text and stop reason land in *seen* under *prefix*."""
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK

    seen[prefix + "text"], seen[prefix + "stop_reason"] = "", None

    async def run() -> None:
        async for event in handle.prompt(
            prompt, timeout=TURN_S  # flake-ok: bounds an engine turn, not a test wait
        ):
            if event.kind == EVENT_TEXT_CHUNK:
                seen[prefix + "text"] += event.text
            elif event.kind == EVENT_COMPLETE:
                seen[prefix + "stop_reason"] = event.stop_reason
                return

    await asyncio.wait_for(run(), timeout=TURN_S + 30)


async def _kill(runtime, seen: dict, key: str = "shutdown_error") -> None:
    try:
        await asyncio.wait_for(
            runtime.kill(expected=True, reason="kas e2e done"), timeout=KILL_S
        )  # flake-ok: bounds an engine process, not a test wait
    except BaseException as exc:  # noqa: BLE001 - recorded; a plain turn fails on it
        seen[key] = repr(exc)[:300]


def _report(handle) -> dict:
    """The session's MCP report after a turn, so the engine's status frames are in it."""
    report = handle.mcp_session_report()
    return {"mcp_registry_dropped": sorted(report.registry_dropped), "mcp_report": report.payload()}


async def one_turn(prompt: str, server: str | None, ready=None) -> dict:
    """One prompt through ``AcpRuntime``, the driver KAS sessions run on."""
    import drive as probe  # noqa: E402 - harness_probe/drive.py, same argv contract

    from kiro_crew.acp.runtime import AcpRuntime

    seen: dict = {}
    runtime = AcpRuntime(work_dir=WORK, acp_backend="kas")
    try:
        await asyncio.wait_for(runtime.spawn(), timeout=STEP_S)
        handle = await asyncio.wait_for(
            runtime.create_session(cwd=WORK, session_key=probe.SESSION_KEY), timeout=STEP_S
        )
        if server is not None:
            seen["server_listed"] = await wait_for_server(server)
        if ready is not None:
            seen["servers_ready"] = await _until(lambda: ready(handle))
        await _prompt(handle, prompt, seen)
        if SCENARIO == "registry":
            seen.update(_report(handle))
    finally:
        await _kill(runtime, seen)
    return seen


async def two_turns_across_a_load(first: str, second: str, server: str) -> dict:
    """Turn one, close the engine, load the session in a new one, turn two.

    The load asks for the engine's replay (``require_replay``), so a load that
    brought no earlier turn back raises instead of passing as a fresh session.
    """
    import drive as probe  # noqa: E402 - harness_probe/drive.py, same argv contract

    from kiro_crew.acp.runtime import AcpRuntime

    seen: dict = {}
    first_runtime = AcpRuntime(work_dir=WORK, acp_backend="kas")
    try:
        await asyncio.wait_for(first_runtime.spawn(), timeout=STEP_S)
        handle = await asyncio.wait_for(
            first_runtime.create_session(cwd=WORK, session_key=probe.SESSION_KEY), timeout=STEP_S
        )
        seen["first_sid"] = handle.session_id
        await _prompt(handle, first, seen, prefix="first_")
    finally:
        await _kill(first_runtime, seen, key="first_shutdown_error")
    # The first engine's server answered tools/list too: wait for a later one.
    lists_before_load = tools_lists(server)
    second_runtime = AcpRuntime(work_dir=WORK, acp_backend="kas")
    try:
        await asyncio.wait_for(second_runtime.spawn(), timeout=STEP_S)
        loaded = await asyncio.wait_for(
            second_runtime.load_session(
                "",
                seen["first_sid"],
                cwd=WORK,
                session_key=probe.SESSION_KEY,
                require_replay=True,
            ),
            timeout=STEP_S,
        )
        seen["server_listed"] = await wait_for_server(server, lists_before_load)
        await _prompt(loaded, second, seen)
    finally:
        await _kill(second_runtime, seen)
    return seen


async def oauth_sign_in(fake) -> dict:
    """A session, then Crew's sign-in for the user's remote OAuth server."""
    import drive as probe  # noqa: E402 - harness_probe/drive.py, same argv contract
    import scenario_oauth

    from kiro_crew.acp.runtime import AcpRuntime

    seen: dict = {}
    runtime = AcpRuntime(work_dir=WORK, acp_backend="kas")
    try:
        await asyncio.wait_for(runtime.spawn(), timeout=STEP_S)
        handle = await asyncio.wait_for(
            runtime.create_session(cwd=WORK, session_key=probe.SESSION_KEY), timeout=STEP_S
        )
        seen.update(await scenario_oauth.sign_in(runtime, handle.session_id, fake))
    finally:
        await _kill(runtime, seen)
    return seen


async def two_chats_asked_at_once() -> dict:
    """Two sessions on one engine, and a turn in both at the same time."""
    import scenario_question

    from kiro_crew.acp.runtime import AcpRuntime

    seen: dict = {}
    runtime = AcpRuntime(work_dir=WORK, acp_backend="kas")
    try:
        await asyncio.wait_for(runtime.spawn(), timeout=STEP_S)
        keys = [f"dashboard:{chat}" for chat in scenario_question.CHATS]
        opening = (runtime.create_session(cwd=WORK, session_key=key) for key in keys)
        handles = await asyncio.wait_for(asyncio.gather(*opening), timeout=STEP_S)
        seen["servers_ready"] = await _until(lambda: all(map(scenario_question.ready, handles)))
        turns = scenario_question.ask_at_once(handles, TURN_S)
        seen.update(await asyncio.wait_for(turns, timeout=TURN_S + 30))
    finally:
        await _kill(runtime, seen)
    return seen


def main() -> None:
    refuse_a_real_home()
    LOGS.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    py_guard.install(NET_PY)

    import drive as probe  # noqa: E402 - harness_probe/drive.py
    import engine_root
    import fake_service
    import oauth_fake
    import registry_fake
    import scenario_env
    import scenario_oauth
    import scenario_question
    import scenario_registry

    from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in

    out: dict = {"ok": False, "scenario": SCENARIO}
    prompt, server, responder, value = PROMPT, None, None, ""
    if SCENARIO == "stdio-env":
        value = scenario_env.new_value()
        scenario_env.write_config(Path(os.environ["KIRO_HOME"]), LOGS, value)
        prompt, server, responder = scenario_env.PROMPT, scenario_env.SERVER, scenario_env.responder
    elif SCENARIO == "load":
        value = scenario_env.new_value()
        scenario_env.write_config(Path(os.environ["KIRO_HOME"]), LOGS, value)
        server, responder = scenario_env.SERVER, scenario_env.responder
    elif SCENARIO == "oauth":
        fake, redirect = oauth_fake.OAuthFake(), ""
    elif SCENARIO == "registry":
        registry = registry_fake.RegistryFake(
            [scenario_registry.SERVER, *scenario_registry.CREW_SERVERS]
        )
        registry.start(ROOT / "tls")
        scenario_registry.write_config(Path(os.environ["KIRO_HOME"]), LOGS)
        prompt, server, responder = scenario_registry.PROMPT, None, scenario_registry.responder
    elif SCENARIO == "question":
        asker, responder = scenario_question.AskingServer(), scenario_question.responder
    elif SCENARIO != "plain":
        raise SystemExit(f"unknown KAS_E2E_SCENARIO {SCENARIO!r}")
    service = fake_service.FakeService(
        LOGS,
        turns=[
            [
                ("assistantResponseEvent", {"content": REPLY}),
                ("metadataEvent", {"stopReason": "END_TURN"}),
            ]
        ],
        responder=responder,
        watch=value.encode("utf-8"),
        answers=(
            {"GetProfile": scenario_registry.profile_answer(registry.catalog_url)}
            if SCENARIO == "registry"
            else None
        ),
    )
    try:
        engine = engine_root.installed(Path(os.environ[engine_root.ENGINE_ROOT_ENV]))
        if engine is None:
            raise RuntimeError(f"no pinned engine under ${engine_root.ENGINE_ROOT_ENV}")
        url = service.start()
        if SCENARIO == "registry":
            from kiro_crew import kas_registry_loopback

            scenario_registry.seed_organization_sign_in(Path(os.environ["KIROCREW_HOME"]))
            # The stand-in for a gateway holding the registry loopback listener.
            kas_registry_loopback.set_listening(True)
            extra_ca = registry.cert
        else:
            seed_placeholder_sign_in(Path(os.environ["KIROCREW_HOME"]))
            extra_ca = None
        wrap = engine_root.wrapper_root(engine, ROOT / "engine-wrap", url, NET_NODE, extra_ca)
        os.environ[BUNDLED_KAS_DIR_ENV] = str(wrap)  # flake-ok: a driver process of its own
        os.environ["CLOUD_CONFIG_ENDPOINT"] = url  # flake-ok: a driver process of its own
        out["sandbox_stand_in"] = probe.stand_in_for_the_sandbox()
        if SCENARIO == "oauth":
            origin = fake.start()
            # Picked once both fakes are listening, so neither can be handed this port.
            redirect = scenario_oauth.redirect_uri(scenario_oauth.free_loopback_port())
            scenario_oauth.write_config(Path(os.environ["KIRO_HOME"]), origin, redirect)
            turns = oauth_sign_in(fake)
        elif SCENARIO == "load":
            turns = two_turns_across_a_load(LOAD_FIRST, scenario_env.PROMPT, server)
        elif SCENARIO == "question":
            scenario_question.write_config(Path(os.environ["KIRO_HOME"]), asker.start())
            turns = two_chats_asked_at_once()
        else:
            ready = scenario_registry.ready(registry) if SCENARIO == "registry" else None
            turns = one_turn(prompt, server, ready)
        out.update(asyncio.run(turns))
        out["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - the test reports it
        out["error"] = f"{type(exc).__name__}: {exc}"[:1500]
        out["traceback"] = traceback.format_exc()[-3000:]
    finally:
        service.stop()
        if SCENARIO == "oauth":
            fake.stop()
        if SCENARIO == "registry":
            registry.stop()
        if SCENARIO == "question":
            asker.stop()
    out["operations"] = service.operations()
    out["unknown"] = service.unknown()
    out["unexpected"] = service.unexpected()
    out["placeholder_bearer_everywhere"] = bool(service.calls) and all(
        call["placeholder_bearer"] for call in service.calls
    )
    node_lines = NET_NODE.read_text(encoding="utf-8").splitlines() if NET_NODE.exists() else []
    out["node_guard_loaded"] = sum(json.loads(line)["kind"] == "loaded" for line in node_lines)
    out["net_node"] = [line for line in node_lines if json.loads(line)["kind"] != "loaded"]
    out["net_py"] = NET_PY.read_text(encoding="utf-8").splitlines() if NET_PY.exists() else []
    if SCENARIO == "load":
        out["first_turn_in_later_requests"] = scenario_env.earlier_turn_comes_back(
            service.calls, LOAD_FIRST, REPLY
        )
    if SCENARIO == "oauth":
        out.update(scenario_oauth.findings(fake, redirect, Path(os.environ["KIROCREW_HOME"])))
    if SCENARIO == "registry":
        out.update(scenario_registry.findings(registry, service.calls, LOGS))
    if SCENARIO == "question":
        out.update(scenario_question.findings(asker, service.calls))
    if SCENARIO in ("stdio-env", "load"):
        out.update(scenario_env.findings(value, service.calls, ROOT))
    (ROOT / "out.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
