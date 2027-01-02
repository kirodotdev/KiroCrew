"""The two boot passes over the enabled apps, and what each one owes.

``vet_enabled_apps`` runs before the listener accepts: it returns only once every orphan
is gone and every resource is registered or revoked, and it builds the indexes all apps
share once, not once per app. ``start_enabled_app_backends`` runs after the accept and
reports each app as soon as nothing is left to do for it. No process is spawned here: the
spawn seam is ``backend.start_app_backend``.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew.apps.backend as bmod
from kiro_crew import platform_compat
from kiro_crew.apps.registration_batch import rebuild_once, registration_batch
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _row(name: str, *, backend: bool = True, **over: Any) -> dict[str, Any]:
    manifest = {"backend": {"entryPoint": "server.py"}} if backend else {}
    return {"name": name, "enabled": True, "origin": "builtin", "manifest": manifest, **over}


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Every collaborator of the two passes, recorded; every app is admitted."""
    calls: dict[str, list[Any]] = {"registered": [], "revoked": [], "started": []}
    monkeypatch.setattr(bmod, "_reap_stale_app_backends", lambda: 0)
    monkeypatch.setattr(bmod, "_app_enabled_state", lambda _n: True)
    monkeypatch.setattr(bmod, "get_app_manifest", lambda _n: None)
    monkeypatch.setattr("kiro_crew.apps.execution.shipped_builtin_app_root", lambda _n: None)
    monkeypatch.setattr("kiro_crew.apps.manager._app_activation_denied", lambda _n, **_k: None)
    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", lambda _n, **_k: None)
    monkeypatch.setattr("kiro_crew.apps.execution.app_execution_denied", lambda _n, **_k: None)
    monkeypatch.setattr(bmod, "_rederive_stale_worker_spec", lambda: None)
    monkeypatch.setattr(bmod, "start_app_backend", lambda n: calls["started"].append(n))
    bridges = "kiro_crew.apps.bridges."
    monkeypatch.setattr(
        bridges + "reconcile_enabled_app_resources",
        lambda n: calls["registered"].append(n) or SimpleNamespace(errors=[]),
    )
    monkeypatch.setattr(bridges + "reconcile_app_skills", lambda _n, **_k: [])
    monkeypatch.setattr(bridges + "_deregister_agents", lambda n, **_kw: calls["revoked"].append(n))
    monkeypatch.setattr(bridges + "_deregister_skills", lambda _n: 0)
    monkeypatch.setattr(bridges + "_deregister_mcp_servers", lambda _n: 0)
    monkeypatch.setattr(bridges + "_scrub_legacy_shared_mcp", lambda _n: 0)
    return calls


class TestVet:
    def test_the_shared_indexes_are_built_once_for_the_whole_pass(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each build scans every app's agents (or skills), so a build per app makes the
        pass grow with apps x agents. Both are finished when the pass returns."""
        from kiro_crew.apps import bridges

        built: list[str] = []
        monkeypatch.setattr(
            bridges, "schedule_materialized_agents_refresh", lambda: built.append("agents")
        )
        monkeypatch.setattr(bridges, "_write_app_skill_links", lambda: built.append("skills"))

        def _register(name: str) -> Any:
            manifest = SimpleNamespace(agents=[], skills=["skills/s"])
            bridges._register_agents(name, manifest, bmod.app_dir(name))
            bridges._register_skills(name, manifest, bmod.app_dir(name))
            return SimpleNamespace(errors=[])

        monkeypatch.setattr(bridges, "reconcile_enabled_app_resources", _register)
        monkeypatch.setattr(
            bmod, "list_apps", lambda **_kw: [_row("one"), _row("two"), _row("three")]
        )

        assert [row["name"] for row in bmod.vet_enabled_apps()] == ["one", "two", "three"]
        assert sorted(built) == ["agents", "skills"]

    def test_it_returns_only_once_the_orphans_are_gone(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The reap overlaps the vet, and still ends before anything is served."""
        registered = threading.Event()
        order: list[str] = []

        def _reap() -> int:
            assert registered.wait(FALLBACK_TIMEOUT_SECS), "the reap held the vet back"
            order.append("reaped")
            return 1

        def _register(_name: str) -> Any:
            order.append("registered")
            registered.set()
            return SimpleNamespace(errors=[])

        monkeypatch.setattr(bmod, "_reap_stale_app_backends", _reap)
        monkeypatch.setattr("kiro_crew.apps.bridges.reconcile_enabled_app_resources", _register)
        monkeypatch.setattr(bmod, "list_apps", lambda **_kw: [_row("one")])
        bmod.vet_enabled_apps()
        order.append("returned")
        assert order == ["registered", "reaped", "returned"]

    def test_it_spawns_nothing(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(bmod, "list_apps", lambda **_kw: [_row("one")])
        bmod.vet_enabled_apps()
        assert seams["registered"] == ["one"]
        assert seams["started"] == []

    def test_a_host_that_cannot_compose_its_policy_does_not_start(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every app is revoked first, so nothing is left behind by the refused start."""

        def _uncomposed(_name: str, **_kw: Any) -> None:
            raise bmod.PlatformCompositionError("companion missing")

        monkeypatch.setattr("kiro_crew.apps.manager._app_activation_denied", _uncomposed)
        monkeypatch.setattr(bmod, "list_apps", lambda **_kw: [_row("one"), _row("two")])
        with pytest.raises(bmod.PlatformCompositionError, match="companion missing"):
            bmod.vet_enabled_apps()
        assert seams["revoked"] == ["one", "two"]
        assert seams["registered"] == []


class TestStart:
    @pytest.mark.parametrize("why", ["denied", "disabled", "spawn raised", "no backend"])
    def test_an_app_that_does_not_come_up_is_no_error(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch, why: str
    ) -> None:
        """What waits for the app must never wait for a spawn that is not coming."""

        def _boom(_name: str) -> None:
            raise RuntimeError("no sandbox")

        if why == "denied":
            monkeypatch.setattr(
                "kiro_crew.apps.manager._app_activation_denied", lambda _n, **_k: "not allowed"
            )
        elif why == "disabled":
            monkeypatch.setattr(bmod, "_app_enabled_state", lambda _n: False)
        elif why == "spawn raised":
            monkeypatch.setattr(bmod, "start_app_backend", _boom)
        row = _row("app", backend=why != "no backend")
        assert bmod.start_enabled_app_backends([row]) == []
        assert seams["started"] == []

    def test_the_fixed_ports_are_reserved_before_any_app_starts(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An app starts when somebody opens it, so one that takes any free port can come
        before the one that needs this port."""
        reserved: list[list[str]] = []
        fixed = _row("fixed")
        fixed["manifest"]["backend"]["port"] = "9150"
        monkeypatch.setattr(bmod, "list_apps", lambda **_kw: [_row("auto"), fixed])
        monkeypatch.setattr(bmod, "_preclaim_fixed_ports", reserved.append)
        bmod.vet_enabled_apps()
        assert reserved == [["fixed"]]

    @pytest.mark.parametrize("why", ["refused", "turned off since", "no backend"])
    def test_an_app_that_will_not_start_reserves_no_port(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch, why: str
    ) -> None:
        """Another app may declare the same port. A claim nobody gives back would keep that
        one down until the next start of the gateway."""
        port = bmod._MIN_PORT + 17
        rows = [_row("ab", backend=why != "no backend"), _row("bc")]
        for one in rows:
            one["manifest"].setdefault("backend", {})["port"] = str(port)
        monkeypatch.setattr(bmod, "list_apps", lambda **_kw: rows)
        monkeypatch.setattr(
            bmod,
            "get_app_manifest",
            lambda _n: SimpleNamespace(backend=SimpleNamespace(port=str(port))),
        )
        if why == "refused":
            monkeypatch.setattr(
                "kiro_crew.apps.manager._app_activation_denied",
                lambda name, **_k: "not allowed" if name == "ab" else None,
            )
        elif why == "turned off since":
            monkeypatch.setattr(bmod, "_app_enabled_state", lambda name: name != "ab")
        monkeypatch.setattr(bmod, "_allocated_ports", {})
        assert [row["name"] for row in bmod.vet_enabled_apps()] == ["ab", "bc"]
        assert bmod._allocated_ports == {"bc": port}

    def test_each_app_is_vetted_again_right_before_its_spawn(
        self, seams: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A policy tightened between the vet and the spawn still holds, and a vet that
        breaks refuses its own app only."""
        monkeypatch.setattr(
            bmod, "list_apps", lambda **_kw: [_row("banned"), _row("broken"), _row("ok")]
        )
        apps = bmod.vet_enabled_apps()

        def _tightened(name: str, **_kw: Any) -> str | None:
            if name == "broken":
                raise OSError("policy unreadable")
            return "banned since" if name == "banned" else None

        monkeypatch.setattr("kiro_crew.apps.manager._app_activation_denied", _tightened)
        bmod.start_enabled_app_backends(apps)
        assert seams["started"] == ["ok"]

    def test_no_spawn_begins_once_the_gateway_is_stopping(
        self, seams: dict[str, list[Any]]
    ) -> None:
        bmod.start_enabled_app_backends([_row("app")], stopping=lambda _name: True)
        assert seams["started"] == []


class TestReapGrace:
    def test_orphans_that_all_ignore_sigterm_share_one_grace_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each still gets its full grace, counted from its own signal."""
        clock = SimpleNamespace(now=100.0, signalled={}, killed={})
        rows = {
            f"app-{i}": {"pid": 900_000_000 + i, "start_time": "ST", "port": 9100 + i}
            for i in range(3)
        }

        def _signal(pid: int, _start: Any, sig: int, **_kw: Any) -> bool:
            (clock.killed if sig == platform_compat.SIGKILL else clock.signalled)[pid] = clock.now
            return True

        monkeypatch.setattr(
            bmod,
            "time",
            SimpleNamespace(
                monotonic=lambda: clock.now,
                sleep=lambda secs: setattr(clock, "now", clock.now + secs),
            ),
        )
        monkeypatch.setattr(bmod, "sel", lambda: SimpleNamespace(log_api_access=lambda **_k: None))
        monkeypatch.setattr(bmod, "_proc_start_time", lambda _pid: "ST")
        monkeypatch.setattr(bmod, "_pid_alive", lambda pid: pid not in clock.killed)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(platform_compat, "pid_liveness", lambda _pid: platform_compat.PID_ALIVE)
        monkeypatch.setattr(platform_compat, "kill_process_tree_pinned", _signal)
        bmod._write_pidfile(rows)

        assert bmod._reap_stale_app_backends() == 3
        waited = {pid: clock.killed[pid] - clock.signalled[pid] for pid in clock.killed}
        assert len(waited) == 3
        assert all(secs >= bmod._REAP_SIGTERM_GRACE for secs in waited.values())
        assert max(waited.values()) < bmod._REAP_SIGTERM_GRACE + 2 * bmod._REAP_POLL_INTERVAL


class TestRegistrationBatch:
    def test_a_nested_batch_and_a_raising_pass_still_rebuild_once(self) -> None:
        built: list[str] = []

        def _index() -> None:
            built.append("index")

        with pytest.raises(RuntimeError, match="pass broke"):
            with registration_batch():
                rebuild_once(_index)
                with registration_batch():
                    rebuild_once(_index)
                assert built == []
                raise RuntimeError("pass broke")
        assert built == ["index"]
        rebuild_once(_index)
        assert built == ["index", "index"]

    def test_one_failing_rebuild_does_not_cost_the_other(self) -> None:
        built: list[str] = []

        def _broken() -> None:
            raise OSError("disk full")

        with registration_batch():
            rebuild_once(_broken)
            rebuild_once(lambda: built.append("other"))
        assert built == ["other"]

    def test_another_thread_rebuilds_at_once(self) -> None:
        """An app enabled on another thread is not left waiting for this pass."""
        built: list[str] = []
        with registration_batch():
            other = threading.Thread(target=rebuild_once, args=(lambda: built.append("now"),))
            other.start()
            other.join(FALLBACK_TIMEOUT_SECS)
            assert built == ["now"]
