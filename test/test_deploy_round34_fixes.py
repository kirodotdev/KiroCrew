"""R34 regression tests (round-34 Codex findings on a659f8e).

F1: the deploy_web migration cleanup must run off the event loop
    (asyncio.to_thread) — it does filesystem I/O during gateway startup.
F2: attach/detach backend helpers must NEVER spawn AWS commands without the
    sandbox chokepoint — the ImportError fallback must fail closed.
"""

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import server

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "src" / "kiro_crew" / "deploy" / "skills" / "artifact-deploy" / "scripts"


class TestF1MigrationOffLoop:
    @pytest.mark.asyncio
    async def test_cleanup_runs_off_the_loop_and_outlives_one_failure(self, monkeypatch):
        from kiro_crew.apps import builtins

        monkeypatch.setattr(builtins, "_MIGRATED_BUILTINS", ["broken", "deploy_web"])
        ran: list[tuple[str, int]] = []

        def cleanup(name: str) -> SimpleNamespace:
            ran.append((name, threading.get_ident()))
            if name == "broken":
                raise OSError("wedged")
            return SimpleNamespace(ok=True, message="", error="")

        monkeypatch.setattr(server, "cleanup_migrated_builtin", cleanup)
        await server._retire_migrated_builtins()

        assert [name for name, _ in ran] == ["broken", "deploy_web"]
        assert threading.get_ident() not in {thread for _, thread in ran}


class TestF2FailClosedSandbox:
    def test_no_unsandboxed_fallback(self):
        for name in ("attach_backend.py", "detach_backend.py"):
            src = (SCRIPTS / name).read_text(encoding="utf-8")
            assert "sandboxed_spawn_argv" in src, name
            # the fail-open fallback shape must be gone
            assert (
                "wrapped_argv, env, cleanup = cmd, None, None" not in src
            ), f"{name}: unsandboxed ImportError fallback must not exist"
            # ImportError path must exit non-zero (fail closed)
            block = src.split("except ImportError", 1)[1][:600]
            assert "sys.exit(1)" in block, f"{name}: ImportError must fail closed"
