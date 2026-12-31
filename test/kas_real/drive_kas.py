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
TURN_S = float(os.environ.get("KAS_E2E_TURN_S", "120"))


def refuse_a_real_home() -> None:
    kiro_home = os.environ.get("KIRO_HOME", "")
    if not kiro_home or not Path(kiro_home).resolve().is_relative_to(ROOT):
        raise RuntimeError(f"KIRO_HOME ({kiro_home or 'unset'}) is not inside the root {ROOT}")
    refuse_outside_root(ROOT, LOGS, WORK, ROOT / "engine-wrap", ROOT / "out.json")


async def one_turn() -> dict:
    """One prompt through ``AcpRuntime``, the driver KAS sessions run on."""
    import drive as probe  # noqa: E402 - harness_probe/drive.py, same argv contract

    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK

    seen: dict = {"text": "", "stop_reason": None}
    runtime = AcpRuntime(work_dir=WORK, acp_backend="kas")
    try:
        await asyncio.wait_for(runtime.spawn(), timeout=180)
        handle = await asyncio.wait_for(
            runtime.create_session(cwd=WORK, session_key=probe.SESSION_KEY), timeout=180
        )

        async def run() -> None:
            async for event in handle.prompt(
                PROMPT, timeout=TURN_S  # flake-ok: bounds an engine turn, not a test wait
            ):
                if event.kind == EVENT_TEXT_CHUNK:
                    seen["text"] += event.text
                elif event.kind == EVENT_COMPLETE:
                    seen["stop_reason"] = event.stop_reason
                    return

        await asyncio.wait_for(run(), timeout=TURN_S + 30)
    finally:
        try:
            await asyncio.wait_for(
                runtime.kill(expected=True, reason="kas e2e done"), timeout=60
            )  # flake-ok: bounds an engine process, not a test wait
        except BaseException as exc:  # noqa: BLE001 - recorded; a plain turn fails on it
            seen["shutdown_error"] = repr(exc)[:300]
    return seen


def main() -> None:
    refuse_a_real_home()
    LOGS.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    py_guard.install(NET_PY)

    import drive as probe  # noqa: E402 - harness_probe/drive.py
    import engine_root
    import fake_service

    from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in

    out: dict = {"ok": False}
    service = fake_service.FakeService(
        LOGS,
        turns=[
            [
                ("assistantResponseEvent", {"content": REPLY}),
                ("metadataEvent", {"stopReason": "END_TURN"}),
            ]
        ],
    )
    try:
        engine = engine_root.installed(Path(os.environ[engine_root.ENGINE_ROOT_ENV]))
        if engine is None:
            raise RuntimeError(f"no pinned engine under ${engine_root.ENGINE_ROOT_ENV}")
        url = service.start()
        seed_placeholder_sign_in(Path(os.environ["KIROCREW_HOME"]))
        wrap = engine_root.wrapper_root(engine, ROOT / "engine-wrap", url, NET_NODE)
        os.environ[BUNDLED_KAS_DIR_ENV] = str(wrap)  # flake-ok: a driver process of its own
        os.environ["CLOUD_CONFIG_ENDPOINT"] = url  # flake-ok: a driver process of its own
        out["sandbox_stand_in"] = probe.stand_in_for_the_sandbox()
        out.update(asyncio.run(one_turn()))
        out["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - the test reports it
        out["error"] = f"{type(exc).__name__}: {exc}"[:1500]
        out["traceback"] = traceback.format_exc()[-3000:]
    finally:
        service.stop()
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
    (ROOT / "out.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
