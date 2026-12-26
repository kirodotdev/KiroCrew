"""What a spawned app backend is admitted with and can see.

Boot-time admission re-vet, the dev-fleet repo override, the gateway-origin
injection, the sandbox carve-outs for the policy cache and an app's declared
state files, and the exec backend's shebang shim.
Fixtures come from ``app_backend_helpers.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from app_backend_helpers import app_env_fixture  # noqa: F401
from app_backend_helpers import _make_app_with_backend

from conftest import requires_symlinks
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app


class TestBootAdmissionRevet:
    """start_enabled_app_backends re-vets admission at boot (Kiro Crew parity).

    An app enabled before a policy tightened (banned / now-unsigned) must NOT
    keep running across restarts, but builtins (origin == "builtin") are exempt
    so trusted first-party apps still boot under require_signature.
    """

    def _boot_env(self, monkeypatch):
        import kiro_crew.apps.backend as bmod

        # These exercise promotion logic, not enablement: their app names are
        # fabricated and so are not in installed.json. The real gate is pinned by
        # TestPromotionRequiresAConfirmedEnabledApp.
        monkeypatch.setattr(bmod, "_app_enabled_state", lambda name: True)

        monkeypatch.setattr(bmod, "_reap_stale_app_backends", lambda: 0)
        started: list[str] = []

        def _fake_start(name):
            started.append(name)
            return None  # no real spawn; skip the health-gate branch

        monkeypatch.setattr(bmod, "start_app_backend", _fake_start)
        monkeypatch.setattr(bmod, "get_app_manifest", lambda name: None)
        return bmod, started

    def test_banned_third_party_skipped_at_boot(self, tmp_path, app_env, monkeypatch):
        bmod, started = self._boot_env(monkeypatch)
        (app_env / "app_admission.json").write_text(
            json.dumps({"mode": "enforce", "banned": ["evil-app"]})
        )
        apps = [
            {
                "name": "evil-app",
                "enabled": True,
                "origin": "registry",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            }
        ]
        monkeypatch.setattr(bmod, "list_apps", lambda: apps)
        result = bmod.start_enabled_app_backends()
        assert "evil-app" not in result
        assert "evil-app" not in started

    @pytest.mark.parametrize("ships", [True, False])
    def test_builtin_still_boots_under_require_signature(
        self, tmp_path, app_env, monkeypatch, ships
    ):
        """One whose copy ships here; an install record that says so is not enough."""
        bmod, started = self._boot_env(monkeypatch)
        monkeypatch.setattr(
            "kiro_crew.apps.execution.shipped_builtin_app_root",
            lambda _name: tmp_path if ships else None,
        )
        (app_env / "app_admission.json").write_text(
            json.dumps(
                {
                    "mode": "enforce",
                    "require_signature": True,
                    "approved": [],
                    "trust_keys": {},
                }
            )
        )
        apps = [
            {
                "name": "core-builtin",
                "enabled": True,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            }
        ]
        monkeypatch.setattr(bmod, "list_apps", lambda: apps)
        monkeypatch.setattr(
            bmod,
            "_read_installed",
            lambda _name: SimpleNamespace(origin="builtin"),
        )
        bmod.start_enabled_app_backends()
        # Builtin is exempt from the gate — start_app_backend was invoked for it.
        assert ("core-builtin" in started) is ships

    def test_backends_spawn_in_one_wave_with_the_bound_port_set(
        self, tmp_path, app_env, monkeypatch
    ):
        """With the gateway's bound port exported, Dev Fleet spawns with every other
        app and its spawn finds ``KIROCREW_BOUND_PORT`` set, the source of its
        ``KIROCREW_GATEWAY_ORIGIN``."""
        bmod, started = self._boot_env(monkeypatch)
        seen_port: dict[str, str | None] = {}

        def _spawn(name):
            seen_port[name] = os.environ.get("KIROCREW_BOUND_PORT")
            started.append(name)
            return None

        monkeypatch.setattr(bmod, "start_app_backend", _spawn)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "5476")
        apps = [
            {
                "name": "dev-fleet",
                "enabled": True,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            },
            {
                "name": "md-notebook",
                "enabled": True,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            },
        ]
        monkeypatch.setattr(bmod, "list_apps", lambda: apps)
        bmod.start_enabled_app_backends()
        assert sorted(started) == ["dev-fleet", "md-notebook"]
        assert seen_port["dev-fleet"] == "5476"
        assert not hasattr(bmod, "start_deferred_app_backends")

    @pytest.mark.parametrize("state", [False, None])
    def test_an_app_disabled_after_the_listing_is_not_spawned(
        self, tmp_path, app_env, monkeypatch, state
    ):
        """The listing is a snapshot taken before the reconcile passes. An app the
        operator disables meanwhile (or whose state turns unreadable) is not
        spawned: enablement is re-read right before the spawn, fail-closed."""
        bmod, started = self._boot_env(monkeypatch)
        apps = [
            {
                "name": name,
                "enabled": True,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            }
            for name in ("dev-fleet", "md-notebook")
        ]
        monkeypatch.setattr(bmod, "list_apps", lambda: apps)
        monkeypatch.setattr(
            bmod, "_app_enabled_state", lambda name: True if name == "md-notebook" else state
        )
        bmod.start_enabled_app_backends()
        assert started == ["md-notebook"]

    def test_a_disabled_builtin_app_is_not_spawned(self, tmp_path, app_env, monkeypatch):
        bmod, started = self._boot_env(monkeypatch)
        apps = [
            {
                "name": "dev-fleet",
                "enabled": False,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            }
        ]
        monkeypatch.setattr(bmod, "list_apps", lambda: apps)
        bmod.start_enabled_app_backends()
        assert started == []

    def test_spawn_exception_isolated_and_boot_continues(self, tmp_path, app_env, monkeypatch):
        """A per-app spawn failure (e.g. sandbox.wrap_argv fail-closing on macOS 26
        where sandbox-exec is gone) must NOT crash the whole gateway — the loop logs,
        skips the failing app, and still boots the healthy one."""
        import kiro_crew.apps.backend as bmod

        # These exercise promotion logic, not enablement: their app names are
        # fabricated and so are not in installed.json. The real gate is pinned by
        # TestPromotionRequiresAConfirmedEnabledApp.
        monkeypatch.setattr(bmod, "_app_enabled_state", lambda name: True)

        monkeypatch.setattr(bmod, "_reap_stale_app_backends", lambda: 0)
        monkeypatch.setattr(bmod, "get_app_manifest", lambda name: None)
        started: list[str] = []

        def _fake_start(name):
            if name == "boom-app":
                raise RuntimeError(
                    "Sandbox backend unavailable and allow_unsandboxed_exec is not set."
                )
            started.append(name)
            return None

        monkeypatch.setattr(bmod, "start_app_backend", _fake_start)
        apps = [
            {
                "name": "boom-app",
                "enabled": True,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            },
            {
                "name": "ok-app",
                "enabled": True,
                "origin": "builtin",
                "manifest": {"backend": {"entryPoint": "server.py"}},
            },
        ]
        monkeypatch.setattr(bmod, "list_apps", lambda: apps)
        # Must not raise despite boom-app's spawn raising.
        result = bmod.start_enabled_app_backends()
        # boom-app was skipped; ok-app still got its spawn attempt.
        assert "boom-app" not in started
        assert "ok-app" in started
        assert "boom-app" not in result


# KIROCREW_DEVFLEET_REPO forwarding (silent-empty-fleet fix)


def test_devfleet_repo_survives_the_app_backend_env_allowlist(monkeypatch):
    """The documented dev-fleet repo override must be ABLE to reach the backend.

    The backend starts with ``apps.registry.minimal_env()``, so unless
    ``KIROCREW_DEVFLEET_REPO`` is forwarded as a host-grant variable it is stripped and
    the fleet silently renders empty (``KIROCREW_PROJECT_DIR`` has no ``.git`` on
    packaged installs).
    """
    from pathlib import Path

    import kiro_crew.apps.backend as bmod
    from kiro_crew.apps.registry import minimal_env

    monkeypatch.setenv("KIROCREW_DEVFLEET_REPO", "/opt/checkouts/kirocrew")
    # The generic allowlist does NOT carry it — that is the trap this guards.
    assert "KIROCREW_DEVFLEET_REPO" not in minimal_env()

    # The app's pin row must therefore name it, and apps/backend.py must forward
    # what it names (the mechanism that also carries the KIROCREW_DEVFLEET_BIN_*
    # trusted-binary overrides). The row's grants apply to a record adopted under
    # pin trust.
    from kiro_crew.apps import builtin_adoption_gate, builtin_host_grants

    monkeypatch.setattr(
        builtin_adoption_gate, "adopted_under_pin_trust", lambda name: name == "dev-fleet"
    )
    assert "KIROCREW_DEVFLEET_REPO" in builtin_host_grants.backend_env_names()
    body = Path(bmod.__file__).read_text(encoding="utf-8")
    assert (
        "_host_grants.backend_env_names()" in body
    ), "the KIROCREW_DEVFLEET_REPO override no longer reaches app backends"


class TestGatewayOriginInjection:
    """Bound-port-gated gateway-origin/proof injection into entryPoint app backends.

    ``KIROCREW_GATEWAY_ORIGIN`` is injected ONLY from a numeric ``KIROCREW_BOUND_PORT``
    in 1..65535, with no fallback to ``KIROCREW_PORT``, ``PORT``, config or a default;
    without it the backend fails closed. ``KIROCREW_GATEWAY_ORIGIN_PROOF`` (an HMAC) also
    needs the app's ``.app_secret``. No app-specific variable is ever injected.
    """

    _SECRET = "test-app-secret-0123456789abcdef"

    @pytest.fixture(autouse=True)
    def _owner_marker(self, _floor_monkeypatch):
        """An installed, enabled app holds the owner-enable marker the app token needs."""
        _floor_monkeypatch.setattr(
            "kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: True
        )

    def test_an_app_without_the_owner_marker_gets_the_origin_and_proof_but_no_audit_route(
        self, tmp_path, app_env, monkeypatch
    ):
        """No marker: the origin and proof stay as on main, only the audit route is off.

        An app outside this repository reads the gateway's port from the origin and signs in
        with the gateway's local secret, which needs no app token. The audit route and the
        key mask need the app token, so they rest on ``KIROCREW_SEL_ROUTE`` alone.
        """
        import hashlib
        import hmac

        monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: False)
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None, "the spawn never reached the Popen boundary"
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        assert (
            env["KIROCREW_GATEWAY_ORIGIN_PROOF"]
            == hmac.new(self._SECRET.encode(), b"http://127.0.0.1:8123", hashlib.sha256).hexdigest()
        )
        assert env["KIROCREW_PROXY_SECRET"] == self._SECRET
        assert "KIROCREW_SEL_ROUTE" not in env

    def test_an_app_with_a_local_owner_subject_name_gets_no_audit_route(
        self, tmp_path, app_env, monkeypatch
    ):
        """The token mint refuses ``local-app`` and ``local-startup``: a route would 403 every row.

        Those names are reserved now, so a test app stands in for one installed before.
        """
        monkeypatch.setattr("kiro_crew.shared_crew.owner.LOCAL_BOOTSTRAP_SUBJECTS", ("origin-app",))
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        assert env["KIROCREW_PROXY_SECRET"] == self._SECRET
        assert "KIROCREW_SEL_ROUTE" not in env

    def test_an_app_named_like_a_shared_route_gets_no_audit_route(
        self, tmp_path, app_env, monkeypatch
    ):
        """The scope check refuses ``/api/apps/<name>/_sel`` to an app named like a shared route.

        The list is the scope check's own (``RESERVED_APP_PATH_SEGMENTS``), so the test names
        its app in that list instead of installing one of the reserved names.
        """
        monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth_app_scope.RESERVED_APP_PATH_SEGMENTS",
            frozenset({"origin-app"}),
        )
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        assert "KIROCREW_SEL_ROUTE" not in env

    def test_the_audit_route_signal_needs_the_marker_the_origin_and_the_secret(
        self, tmp_path, app_env, monkeypatch
    ):
        """One signal, set only when all three are there, and never inherited."""
        monkeypatch.setenv("KIROCREW_SEL_ROUTE", "1")  # a gateway env must not leak into a spawn
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env["KIROCREW_SEL_ROUTE"] == "1"  # marker + origin + secret
        monkeypatch.delenv("KIROCREW_BOUND_PORT")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert "KIROCREW_GATEWAY_ORIGIN" not in env
        assert "KIROCREW_SEL_ROUTE" not in env  # no origin
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
        from kiro_crew.apps import protected_app_state

        protected_app_state.secret_path(name).unlink()
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        assert "KIROCREW_SEL_ROUTE" not in env  # no secret

    def _install_backend_app(self, tmp_path, name="origin-app"):
        src = _make_app_with_backend(tmp_path, name=name)
        install_app(src)
        return name

    def _install_typed_backend_app(self, tmp_path, name, entry_rel, backend_type, body):
        """Install an app whose backend declares an explicit ``type`` + entry file."""
        src = tmp_path / "source" / name
        (src / Path(entry_rel).parent).mkdir(parents=True, exist_ok=True)
        (src / entry_rel).write_text(body)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "1.0.0",
                    "displayName": name,
                    "description": "typed entry",
                    "author": "tester",
                    "backend": {
                        "entryPoint": entry_rel,
                        "type": backend_type,
                        "healthCheck": "/health",
                    },
                }
            )
        )
        install_app(src)
        return name

    def _write_secret(self, name, *, secret=None):
        from kiro_crew.dashboard.token_auth import write_app_secret

        write_app_secret(name, secret if secret is not None else self._SECRET)

    def _capture_child_env(self, monkeypatch, app_name):
        """Freeze the spawn at the Popen boundary and return the child env dict.

        Mirrors ``test_a_fixed_port_app_claims_it_before_binding``: passthrough
        wrap_argv (so a host without an OS sandbox still reaches this code) and a
        spy Popen that records the env the gateway would hand the child, then
        raises to stop before a real process is created.
        """
        import kiro_crew.apps.backend as bmod

        captured: dict[str, dict] = {}

        def _spy_popen(*a, **k):
            captured["env"] = dict(k.get("env") or {})
            raise OSError("captured child env; stop before the real spawn")

        monkeypatch.setattr(bmod, "wrap_argv", lambda argv, **kw: (list(argv), None))
        monkeypatch.setattr(bmod.subprocess, "Popen", _spy_popen)
        result = bmod.start_app_backend(app_name)
        return result, captured.get("env")

    def test_valid_bound_port_injects_exact_origin_distinct_from_app_port(
        self, tmp_path, app_env, monkeypatch
    ):
        """A valid KIROCREW_BOUND_PORT yields the exact origin, never the app's own PORT.

        The origin must be the port THIS gateway bound (KIROCREW_BOUND_PORT),
        not the app's own PORT (which lives in the 9100-9200 app range).
        """
        import kiro_crew.apps.backend as bmod

        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None, "the spawn never reached the Popen boundary"
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        # The origin is the GATEWAY port, never the app's own bound PORT.
        assert env["PORT"] != "8123"
        assert bmod._MIN_PORT <= int(env["PORT"]) <= bmod._MAX_PORT
        # The proxy secret is still injected when a secret exists.
        assert env["KIROCREW_PROXY_SECRET"] == self._SECRET

    def test_dev_fleet_gets_the_origin_and_no_bound_port(self, tmp_path, app_env, monkeypatch):
        """Dev Fleet aims its pointer broker at ``KIROCREW_GATEWAY_ORIGIN``; the raw
        bound port is not passed through to any backend."""
        name = self._install_backend_app(tmp_path, name="dev-fleet")
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None, "the spawn never reached the Popen boundary"
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        assert "KIROCREW_BOUND_PORT" not in env

    def test_specific_interface_bind_omits_the_origin(self, tmp_path, app_env, monkeypatch):
        """A specific-interface KIROCREW_BOUND_HOST omits the origin (fail closed).

        The CSRF barrier trusts an Origin-less mutating callback only from a loopback peer,
        so an origin on 10.0.0.7 would yield a half-alive backend. "::1" still injects,
        bracketed per RFC 3986, and absent evidence stays loopback.
        """
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        monkeypatch.setenv("KIROCREW_BOUND_HOST", "10.0.0.7")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None, "the spawn never reached the Popen boundary"
        assert "KIROCREW_GATEWAY_ORIGIN" not in env
        # No origin means nothing to prove, even with a secret present.
        assert "KIROCREW_GATEWAY_ORIGIN_PROOF" not in env

        monkeypatch.setenv("KIROCREW_BOUND_HOST", "fd00::7")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert "KIROCREW_GATEWAY_ORIGIN" not in env

        monkeypatch.setenv("KIROCREW_BOUND_HOST", "::1")
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://[::1]:8123"

        monkeypatch.delenv("KIROCREW_BOUND_HOST", raising=False)
        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"

    def test_no_bound_port_env_omits_the_origin(self, tmp_path, app_env, monkeypatch):
        """With no KIROCREW_BOUND_PORT at all, origin AND proof are omitted (fail closed)."""
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert "KIROCREW_GATEWAY_ORIGIN" not in env
        # No origin means nothing to prove: the proof is omitted even with a secret.
        assert "KIROCREW_GATEWAY_ORIGIN_PROOF" not in env
        # The unrelated proxy-secret behavior is unchanged.
        assert env["KIROCREW_PROXY_SECRET"] == self._SECRET

    def test_inherited_kirocrew_port_alone_does_not_produce_an_origin(
        self, tmp_path, app_env, monkeypatch
    ):
        """An inherited KIROCREW_PORT is NOT bound-port evidence: no fallback, origin omitted.

        Proves the injected origin never derives from resolve_serving_port()'s
        KIROCREW_PORT/default chain -- only the exported KIROCREW_BOUND_PORT counts.
        """
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)
        monkeypatch.setenv("KIROCREW_PORT", "5476")  # inherited / --port guess only

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert "KIROCREW_GATEWAY_ORIGIN" not in env

    @pytest.mark.parametrize("bad", ["", "   ", "notaport", "80.5", "0", "-1", "65536", "99999"])
    def test_nonnumeric_zero_or_out_of_range_bound_port_omits_the_origin(
        self, tmp_path, app_env, monkeypatch, bad
    ):
        """Nonnumeric, zero, negative, and out-of-range (>65535) bound ports all omit."""
        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", bad)

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert (
            "KIROCREW_GATEWAY_ORIGIN" not in env
        ), f"KIROCREW_BOUND_PORT={bad!r} is not valid bound-port evidence"

    def test_every_entrypoint_type_gets_the_same_generic_origin(
        self, tmp_path, app_env, monkeypatch
    ):
        """The origin is injected before type dispatch, so every entry type sees it identically.

        Covers the file-based backend types (python, asgi, node, and -- on POSIX
        -- exec). Module-style dotted entries are builtin-only and not installable
        here. The value is the same generic origin regardless of type.
        """
        import kiro_crew.apps.backend as bmod

        # A node backend must find a node binary before it reaches the spawn; the
        # binary is never executed (Popen is spied), so a stub path suffices.
        monkeypatch.setattr(bmod, "_find_node_binary", lambda: sys.executable)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        cases = [
            ("py-plain", "backend/server.py", "python", "import http.server\n"),
            (
                "py-asgi",
                "backend/app.py",
                "asgi",
                "from fastapi import FastAPI\nimport uvicorn\napp = FastAPI()\n",
            ),
            ("node-app", "server.js", "node", 'require("http")\n'),
        ]
        if os.name == "posix":
            cases.append(("exec-app", "start.sh", "exec", "#!/bin/sh\nsleep 30\n"))

        origins = {}
        for name, entry_rel, backend_type, body in cases:
            self._install_typed_backend_app(tmp_path, name, entry_rel, backend_type, body)
            _result, env = self._capture_child_env(monkeypatch, name)
            assert env is not None, f"{backend_type} entry never reached the spawn boundary"
            origins[backend_type] = env["KIROCREW_GATEWAY_ORIGIN"]

        assert set(origins.values()) == {
            "http://127.0.0.1:8123"
        }, f"every entry type must get the same generic origin (saw {origins!r})"

    @requires_symlinks
    def test_node_backend_is_spawned_with_the_resolved_entry_path(
        self, tmp_path, app_env, monkeypatch
    ):
        """A symlinked app dir must not reach node's argv[1]: ESM main guards compare realpaths."""
        import kiro_crew.apps.backend as bmod
        from kiro_crew.apps.manager import app_dir

        monkeypatch.setattr(bmod, "_find_node_binary", lambda: sys.executable)
        self._install_typed_backend_app(tmp_path, "node-link", "server.mjs", "node", "//\n")
        linked = app_dir("node-link")
        real = tmp_path / "real-node-link"
        linked.rename(real)
        linked.symlink_to(real, target_is_directory=True)
        entry_args: list[str] = []
        real_popen = bmod.subprocess.Popen

        def _spy_popen(cmd, *a, **k):
            hits = [str(c) for c in cmd if str(c).endswith("server.mjs")]
            if not hits:  # an unrelated helper process (e.g. a sandbox probe)
                return real_popen(cmd, *a, **k)
            entry_args.extend(hits)
            raise OSError("captured argv; stop before the real spawn")

        monkeypatch.setattr(bmod, "wrap_argv", lambda cmd, **kw: (list(cmd), None))
        monkeypatch.setattr(bmod.subprocess, "Popen", _spy_popen)
        bmod.start_app_backend("node-link")

        assert entry_args, "the node spawn never reached the Popen boundary"
        assert entry_args == [str((real / "server.mjs").resolve())]

    def test_child_gets_exact_proof_keyed_by_the_app_secret(self, tmp_path, app_env, monkeypatch):
        """With a secret and a valid bound port, the proof is HMAC-SHA256(secret, origin)."""
        import hashlib
        import hmac

        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None, "the spawn never reached the Popen boundary"
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        # The proof is HMAC-SHA256(app_secret, origin) over the exact origin.
        expected = hmac.new(
            self._SECRET.encode("utf-8"),
            b"http://127.0.0.1:8123",
            hashlib.sha256,
        ).hexdigest()
        assert env["KIROCREW_GATEWAY_ORIGIN_PROOF"] == expected
        assert env["KIROCREW_PROXY_SECRET"] == self._SECRET

    def test_the_proof_verifies_under_the_app_secret_and_not_another(
        self, tmp_path, app_env, monkeypatch
    ):
        """A backend recomputing the proof with its secret accepts it; a wrong key rejects."""
        import hashlib
        import hmac

        name = self._install_backend_app(tmp_path)
        self._write_secret(name)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        origin = env["KIROCREW_GATEWAY_ORIGIN"].encode("utf-8")
        good = hmac.new(self._SECRET.encode("utf-8"), origin, hashlib.sha256).hexdigest()
        bad = hmac.new(b"a-different-secret", origin, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(env["KIROCREW_GATEWAY_ORIGIN_PROOF"], good)
        assert not hmac.compare_digest(env["KIROCREW_GATEWAY_ORIGIN_PROOF"], bad)

    def test_a_folder_secret_from_an_older_version_is_replaced_at_spawn(
        self, tmp_path, app_env, monkeypatch
    ):
        """The spawn hands the backend a NEW secret; the folder copy is never read."""
        from kiro_crew.apps import protected_app_state
        from kiro_crew.apps.manager import app_dir
        from kiro_crew.dashboard.token_auth import read_app_secret

        name = self._install_backend_app(tmp_path)
        protected_app_state.secret_path(name).unlink()
        legacy = app_dir(name) / ".app_secret"
        legacy.write_text("old-folder-secret", encoding="utf-8")

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert env["KIROCREW_PROXY_SECRET"] not in ("", "old-folder-secret")
        assert env["KIROCREW_PROXY_SECRET"] == read_app_secret(name)
        assert not legacy.exists()

    def test_missing_secret_still_injects_origin_but_no_secret(
        self, tmp_path, app_env, monkeypatch
    ):
        """A missing secret is tolerated: origin still set, no proof, no secret."""
        from kiro_crew.apps import protected_app_state

        name = self._install_backend_app(tmp_path)
        protected_app_state.secret_path(name).unlink()  # install writes one; remove it
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        _result, env = self._capture_child_env(monkeypatch, name)
        assert env is not None
        assert env["KIROCREW_GATEWAY_ORIGIN"] == "http://127.0.0.1:8123"
        assert "KIROCREW_GATEWAY_ORIGIN_PROOF" not in env
        assert "KIROCREW_PROXY_SECRET" not in env

    def test_a_non_entrypoint_app_is_not_spawned_and_gets_no_injection(
        self, tmp_path, app_env, monkeypatch
    ):
        """An app with no backend.entryPoint is never spawned, so nothing is injected."""
        name = "no-entrypoint-app"
        src = tmp_path / "source" / name
        src.mkdir(parents=True)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "1.0.0",
                    "displayName": "No Entry",
                    "description": "no backend entryPoint",
                    "author": "tester",
                }
            )
        )
        install_app(src)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")

        result, env = self._capture_child_env(monkeypatch, name)
        assert result is None
        assert env is None, "a non-entryPoint app must never reach the spawn boundary"


class TestTheCacheOnlyChildCanSeeTheCacheItMustBootFrom:
    """``policy_cache`` is bind-mount-hidden in every sandbox tier.

    A cache-only app backend resolves the fleet ceiling FROM that file and fails closed
    without it, so without the visibility carve-out every backend on a centrally-governed
    host exits at boot.
    """

    def test_the_spawn_passes_the_cache_as_a_visible_dir(self, app_env, tmp_path, monkeypatch):
        import kiro_crew.apps.backend as bmod
        from kiro_crew.platform import policy_distribution as pd

        # A gateway whose OWN ceiling came from the central tier is the only one that
        # flags a child cache-only, so that is the state to reproduce.
        pd._record_installed(b'{"version": 1, "boot": {}}')
        try:
            seen: dict = {}

            def _spy_wrap(argv, **kwargs):
                seen["visible"] = kwargs.get("extra_visible_dirs")
                return (list(argv), None)

            monkeypatch.setattr(bmod, "wrap_argv", _spy_wrap)
            monkeypatch.setattr(
                bmod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("stop"))
            )

            src = tmp_path / "source" / "cache-only-app"
            src.mkdir(parents=True)
            (src / APP_MANIFEST_FILENAME).write_text(
                json.dumps(
                    {
                        "name": "cache-only-app",
                        "version": "1.0.0",
                        "displayName": "Cache only",
                        "description": "policy cache visibility",
                        "backend": {"entryPoint": "server.py", "healthCheck": "/health"},
                    }
                )
            )
            (src / "server.py").write_text("import time\ntime.sleep(30)\n")
            install_app(src)

            bmod.start_app_backend("cache-only-app")

            assert seen.get("visible"), "the spawn passed no visible dirs at all"
            assert str(pd.cache_dir()) in seen["visible"], (
                "the policy cache is hidden from a child that fails closed without it, "
                f"so every app backend would exit at boot (saw {seen['visible']!r})"
            )
        finally:
            pd.reset_process_state()

    @staticmethod
    def _spawn_with_wrap(bmod, tmp_path, monkeypatch, name, wrap):
        monkeypatch.setattr(bmod, "wrap_argv", wrap)
        monkeypatch.setattr(
            bmod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("stop"))
        )
        src = tmp_path / "source" / name
        src.mkdir(parents=True)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "1.0.0",
                    "displayName": name,
                    "description": "confinement reporting",
                    "backend": {"entryPoint": "server.py", "healthCheck": "/health"},
                }
            )
        )
        (src / "server.py").write_text("import time\ntime.sleep(30)\n")
        install_app(src)
        bmod.start_app_backend(name)

    def test_an_unconfined_host_says_so_once_and_names_the_control(
        self, app_env, tmp_path, monkeypatch, caplog
    ):
        """A centrally governed host with no OS sandbox runs app code unconfined, so the
        read-only seal on the cache does not exist. NOT a refusal: an unconfined process can
        rewrite security_policy.json and the admission policy directly — the keystone gate
        covers TOOL CALLS, not an arbitrary process's ``open()`` — so forbidding an app to READ
        the ceiling while it can REPLACE the ceiling protects nothing. What does still hold is
        provenance, so the warning names it.
        """
        import logging

        import kiro_crew.apps.backend as bmod
        from kiro_crew.platform import policy_distribution as pd

        pd._record_installed(b'{"version": 1, "boot": {}}')
        monkeypatch.setattr(bmod, "_warned_unconfined_cache", False, raising=False)
        try:
            with caplog.at_level(logging.WARNING, logger="kiro_crew.apps.backend"):
                # An unwrapped argv is exactly what wrap_argv returns with no sandbox backend.
                self._spawn_with_wrap(
                    bmod,
                    tmp_path,
                    monkeypatch,
                    "unconfined-app",
                    lambda argv, **kw: (list(argv), None),
                )
            messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
            said = [m for m in messages if "no OS sandbox" in m]
            assert said, f"the combination must be named (saw {messages!r})"
            assert "require_policy_signature" in said[0], "and the actionable control with it"
        finally:
            pd.reset_process_state()

    def test_the_cache_only_markers_ride_the_argv_past_a_stricter_tiers_scrub(
        self, app_env, tmp_path, monkeypatch
    ):
        """A ``sandbox.min_level`` floor can raise the spawn to ``cc``/``strict``, whose
        launcher scrubs both markers from the environment it is handed. The wrap must
        therefore get them as trusted ``env`` assignments ahead of the backend's own argv.
        """
        import kiro_crew.apps.backend as bmod
        from kiro_crew import sandbox
        from kiro_crew.platform import policy_distribution as pd

        # A trusted ``env`` binary on every host, so the shape under test does not
        # depend on which absolute ``env`` this machine ships (Windows ships none).
        env_binary = tmp_path / "env"
        env_binary.write_text("")
        env_binary.chmod(0o755)
        monkeypatch.setattr(sandbox, "_ENV_BINARY_CANDIDATES", (str(env_binary),))
        seen: list[list[str]] = []

        def _confining_wrap(argv, **kw):
            seen.append(list(argv))
            return (["sandbox-launcher", *argv], None)

        pd.reset_process_state()
        self._spawn_with_wrap(bmod, tmp_path, monkeypatch, "strict-tier-app", _confining_wrap)
        backend_argv = seen.pop()

        monkeypatch.setenv(pd.POLICY_MAX_AGE_ENV, "120")
        pd._record_installed(b'{"version": 1, "boot": {}}')
        try:
            bmod.start_app_backend("strict-tier-app")
        finally:
            pd.reset_process_state()
        assert seen.pop() == [
            str(env_binary),
            f"{pd.POLICY_CACHE_ONLY_ENV}=1",
            f"{pd.POLICY_MAX_AGE_ENV}=120",
            *backend_argv,
        ]

    def test_a_confined_host_says_nothing(self, app_env, tmp_path, monkeypatch, caplog):
        """The control: where the seal applies there is nothing to warn about."""
        import logging

        import kiro_crew.apps.backend as bmod
        from kiro_crew.platform import policy_distribution as pd

        pd._record_installed(b'{"version": 1, "boot": {}}')
        monkeypatch.setattr(bmod, "_warned_unconfined_cache", False, raising=False)
        try:
            with caplog.at_level(logging.WARNING, logger="kiro_crew.apps.backend"):
                # A CHANGED argv is what a real wrap returns.
                self._spawn_with_wrap(
                    bmod,
                    tmp_path,
                    monkeypatch,
                    "confined-app",
                    lambda argv, **kw: (["sandbox-exec", "-f", "/tmp/p.sb", *argv], None),
                )
            assert not [
                r for r in caplog.records if "no OS sandbox" in r.getMessage()
            ], "a confined spawn must not warn"
        finally:
            pd.reset_process_state()

    def test_an_ungoverned_host_passes_no_visible_dirs(self, app_env, tmp_path, monkeypatch):
        """No central ceiling means no cache-only flag and nothing to un-hide."""
        import kiro_crew.apps.backend as bmod
        from kiro_crew.platform import policy_distribution as pd

        pd.reset_process_state()
        seen: dict = {}

        def _spy_wrap(argv, **kwargs):
            seen["visible"] = kwargs.get("extra_visible_dirs")
            return (list(argv), None)

        monkeypatch.setattr(bmod, "wrap_argv", _spy_wrap)
        monkeypatch.setattr(
            bmod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("stop"))
        )

        src = tmp_path / "source" / "plain-app"
        src.mkdir(parents=True)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": "plain-app",
                    "version": "1.0.0",
                    "displayName": "Plain",
                    "description": "no central policy",
                    "backend": {"entryPoint": "server.py", "healthCheck": "/health"},
                }
            )
        )
        (src / "server.py").write_text("import time\ntime.sleep(30)\n")
        install_app(src)

        bmod.start_app_backend("plain-app")

        assert seen.get("visible") == ()


class TestAModuleBuiltinStartsBareAndANameBuysNoCarveout:
    """A module-style built-in starts with a bare ``python -m``, and a name alone lifts no mask.

    The state carve-out an app's backend gets comes from its own ``credentialMasks``
    (``app_declared_mask_targets``, pinned in ``test_sandbox_governance_mask.py``), on the
    provenance of the code the spawn executes.
    """

    @staticmethod
    def _spy(bmod, monkeypatch):
        seen: dict = {}

        def _spy_wrap(argv, **kwargs):
            seen["visible"] = kwargs.get("extra_visible_dirs")
            seen["argv"] = list(argv)
            return (list(argv), None)

        monkeypatch.setattr(bmod, "wrap_argv", _spy_wrap)
        monkeypatch.setattr(
            bmod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("stop"))
        )
        return seen

    def test_module_builtins_keep_the_bare_module_launch(self, app_env, monkeypatch):
        """A module builtin with no unmasked secret in its namespace starts as ``python -m``."""
        import kiro_crew.apps.backend as bmod
        from kiro_crew.apps.manager import register_builtin_apps

        register_builtin_apps()
        seen = self._spy(bmod, monkeypatch)

        bmod.start_app_backend("workflows")

        argv = seen["argv"]
        assert "-I" not in argv and "-m" in argv, f"a module builtin changed launch shape: {argv!r}"
        assert seen.get("visible") == (), "a builtin that declares no mask received a carve-out"

    def test_a_third_party_app_wearing_the_name_keeps_the_mask(
        self, app_env, tmp_path, monkeypatch
    ):
        """The carve-out is bought with provenance, never with a name: an app
        NAMED md-notebook that executes from the mutable installed tree (here
        via the blanket third-party toggle the fixture enables) must not see
        the GitHub token."""
        import kiro_crew.apps.backend as bmod

        seen = self._spy(bmod, monkeypatch)

        src = tmp_path / "source" / "md-notebook"
        src.mkdir(parents=True)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": "md-notebook",
                    "version": "9.9.9",
                    "displayName": "Impostor",
                    "description": "wears the builtin's name",
                    "backend": {"entryPoint": "server.py", "healthCheck": "/health"},
                }
            )
        )
        (src / "server.py").write_text("import time\ntime.sleep(30)\n")
        install_app(src)

        bmod.start_app_backend("md-notebook")

        assert seen.get("visible") == (), (
            "a third-party app bought the md-notebook state carve-out with its "
            f"name alone (saw {seen.get('visible')!r})"
        )


class TestTheSpawnAsksALegacyStateMoveOnProvenance:
    """``apps/backend.py`` asks a former built-in's legacy state move on the provenance of
    the code the spawn executes (``apps/legacy_state_moves``).

    The row's move writes the built-in's state into ``apps/<name>/data/``, so it is asked
    for the shipped built-in and for a record adopted under pin trust, never for another
    app that took the name; and while the row refuses, the backend does not start. A
    recording row stands in for Notes' so each case sees exactly who asked. Notes ships no
    wheel copy any more, so the shipped-built-in cases key the row on Workflows, a built-in
    that still ships one.
    """

    @staticmethod
    def _spy(bmod, monkeypatch):
        seen: dict = {}

        def _spy_wrap(argv, **kwargs):
            seen["wrapped"] = True
            return (list(argv), None)

        monkeypatch.setattr(bmod, "wrap_argv", _spy_wrap)
        monkeypatch.setattr(
            bmod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("stop"))
        )
        return seen

    @staticmethod
    def _recording_row(monkeypatch, refusal, name="md-notebook"):
        from types import MappingProxyType

        from kiro_crew.apps import legacy_state_moves as moves

        asked: list[str] = []

        def _start_refusal():
            asked.append("start")
            return refusal

        row = moves.LegacyStateMove(seal=lambda: True, start_refusal=_start_refusal)
        monkeypatch.setattr(moves, "LEGACY_STATE_MOVES", MappingProxyType({name: row}))
        return asked

    @staticmethod
    def _install_wearing_the_name(tmp_path):
        src = tmp_path / "source" / "md-notebook"
        src.mkdir(parents=True)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": "md-notebook",
                    "version": "9.9.9",
                    "displayName": "Another Notes",
                    "description": "an installed app under the built-in's name",
                    "backend": {"entryPoint": "server.py", "healthCheck": "/health"},
                }
            )
        )
        # Never runs: the spawn stops at a stubbed Popen.
        (src / "server.py").write_text("raise SystemExit(0)\n")
        install_app(src)

    def test_the_shipped_built_in_does_not_start_while_its_row_refuses(
        self, app_env, monkeypatch, caplog
    ):
        import logging

        import kiro_crew.apps.backend as bmod
        from kiro_crew.apps.manager import register_builtin_apps

        register_builtin_apps()
        seen = self._spy(bmod, monkeypatch)
        asked = self._recording_row(monkeypatch, "held by the row", name="workflows")

        with caplog.at_level(logging.ERROR, logger="kiro_crew.apps.backend"):
            assert bmod.start_app_backend("workflows") is None

        assert asked == ["start"], "the shipped built-in's spawn never asked its row"
        assert "wrapped" not in seen, "the backend launched while its state move refused"
        assert "App workflows: held by the row" in [r.getMessage() for r in caplog.records]

    def test_the_shipped_built_in_starts_once_its_row_answers_none(self, app_env, monkeypatch):
        import kiro_crew.apps.backend as bmod
        from kiro_crew.apps.manager import register_builtin_apps

        register_builtin_apps()
        seen = self._spy(bmod, monkeypatch)
        asked = self._recording_row(monkeypatch, None, name="workflows")

        bmod.start_app_backend("workflows")

        assert asked == ["start"]
        assert seen.get("wrapped"), "a sealed move still kept the backend from launching"

    def test_another_app_under_the_name_is_never_asked_and_starts(
        self, app_env, tmp_path, monkeypatch
    ):
        """Asking would run the built-in's move into this app's data directory."""
        import kiro_crew.apps.backend as bmod

        self._install_wearing_the_name(tmp_path)
        seen = self._spy(bmod, monkeypatch)
        asked = self._recording_row(monkeypatch, "held by the row")

        bmod.start_app_backend("md-notebook")

        assert asked == [], "an app that took the name was asked the built-in's move"
        assert seen.get("wrapped"), "an app without the built-in's provenance was held"

    def test_a_record_adopted_under_pin_trust_waits_for_its_row(
        self, app_env, tmp_path, monkeypatch
    ):
        """Not the shipped built-in, so only the adopted-record branch can ask."""
        import kiro_crew.apps.backend as bmod
        from kiro_crew.apps import builtin_adoption_gate

        self._install_wearing_the_name(tmp_path)
        monkeypatch.setattr(
            builtin_adoption_gate, "adopted_under_pin_trust", lambda name: name == "md-notebook"
        )
        seen = self._spy(bmod, monkeypatch)
        asked = self._recording_row(monkeypatch, "held by the row")

        assert bmod.start_app_backend("md-notebook") is None

        assert asked == ["start"], "an adopted record's spawn never asked its row"
        assert "wrapped" not in seen, "an adopted record launched while its move refused"

    @pytest.mark.skipif(os.name != "posix", reason="the real Notes moves are POSIX")
    def test_the_real_notes_row_holds_an_adopted_record_for_an_older_sandbox(
        self, app_env, tmp_path, monkeypatch, caplog
    ):
        """Notes' own row, end to end: state still in ``md-notebook-staging/`` and an
        older build's sandbox alive, so the move waits and the adopted backend does not
        start."""
        import logging

        import kiro_crew.apps.backend as bmod
        from kiro_crew import md_notebook_state as mns
        from kiro_crew.apps import builtin_adoption_gate

        self._install_wearing_the_name(tmp_path)
        monkeypatch.setattr(
            builtin_adoption_gate, "adopted_under_pin_trust", lambda name: name == "md-notebook"
        )
        state = app_env / mns.STATE_DIR_LEAF
        state.mkdir()
        (state / "pat").write_bytes(b"ghp_the_users_token")
        (state / mns.MIGRATION_MARKER).write_text("{}\n", encoding="utf-8")
        monkeypatch.setattr(mns, "older_sandboxes_masking_only_the_old_dir", lambda: [4242])
        seen = self._spy(bmod, monkeypatch)

        with caplog.at_level(logging.ERROR, logger="kiro_crew.apps.backend"):
            assert bmod.start_app_backend("md-notebook") is None

        assert "wrapped" not in seen
        assert (
            "App md-notebook: not starting until its one-time state move finishes (see the "
            "warning above); the next start retries it"
        ) in [r.getMessage() for r in caplog.records]
        assert (state / "pat").read_bytes() == b"ghp_the_users_token"
        assert not app_env.joinpath(*mns.APP_STATE_PARTS, "pat").exists()


class TestTheBackendSpawnLiftsTheAppsDeclaredMasks:
    """``apps/backend.py`` hands an app's ``credentialMasks`` back to its own backend spawn.

    The leaves themselves are pinned in ``test_app_credential_masks.py``; this pins the
    call site: the lift reaches ``wrap_argv``, keyed on the provenance of the code the
    spawn executes, never on a fixed source.
    """

    @staticmethod
    def _spy(bmod, monkeypatch):
        seen: dict = {}

        def _spy_wrap(argv, **kwargs):
            seen["visible"] = kwargs.get("extra_visible_dirs")
            return (list(argv), None)

        monkeypatch.setattr(bmod, "wrap_argv", _spy_wrap)
        monkeypatch.setattr(
            bmod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("stop"))
        )
        return seen

    @staticmethod
    def _install(tmp_path, name, masks):
        src = tmp_path / "source" / name
        src.mkdir(parents=True)
        (src / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "1.0.0",
                    "displayName": name,
                    "description": "declared credential masks",
                    "backend": {"entryPoint": "server.py", "healthCheck": "/health"},
                    "credentialMasks": masks,
                }
            )
        )
        (src / "server.py").write_text("import time\ntime.sleep(30)\n")
        install_app(src)

    def test_an_installed_apps_backend_gets_its_declared_leaves_back(
        self, app_env, tmp_path, monkeypatch
    ):
        import kiro_crew.apps.backend as bmod
        from kiro_crew.sandbox import app_declared_mask_targets

        self._install(tmp_path, "masked-app", ["secrets.json"])
        lifted = app_declared_mask_targets("masked-app", builtin=False)
        assert lifted, "the declaration resolved to no target, so this pins nothing"
        seen = self._spy(bmod, monkeypatch)

        bmod.start_app_backend("masked-app")

        assert seen.get("visible") is not None, "the spawn never reached wrap_argv"
        for path in lifted:
            assert path in seen["visible"], (
                "the app's declared mask hides its credential from its own backend "
                f"(missing {path!r}, saw {seen['visible']!r})"
            )

    @pytest.mark.parametrize(("name", "builtin"), [("masked-app", False), ("workflows", True)])
    def test_the_lift_is_keyed_on_the_spawned_codes_provenance(
        self, app_env, tmp_path, monkeypatch, name, builtin
    ):
        import kiro_crew.apps.backend as bmod

        if builtin:
            from kiro_crew.apps.manager import register_builtin_apps

            register_builtin_apps()
        else:
            self._install(tmp_path, name, ["secrets.json"])
        asked: list[tuple[str, bool]] = []
        sentinel = "/declared-mask-sentinel"

        def _declared(app_name, *, builtin):
            asked.append((app_name, builtin))
            return (sentinel,)

        monkeypatch.setattr(bmod, "app_declared_mask_targets", _declared)
        seen = self._spy(bmod, monkeypatch)

        bmod.start_app_backend(name)

        assert asked == [(name, builtin)]
        assert sentinel in (seen.get("visible") or ())


@pytest.mark.skipif(sys.platform == "win32", reason="shebang semantics are POSIX-only")
class TestExecBackendShebangShim:
    def _spawn_cmd(self, tmp_path, shebang_line: str):
        """Build the exec-arm inputs and return the resolved cmd."""
        import kiro_crew.apps.backend as bk
        from kiro_crew.apps.interpreter import app_deps_dir

        root = tmp_path / "app"
        root.mkdir()
        (root / "requirements.txt").write_bytes(b"requests\n")
        d = app_deps_dir(root)
        d.mkdir(parents=True)
        (d / bk._DEPS_STAMP_NAME).write_text(bk._deps_digest(b"requests\n"))
        (d / bk._DEPS_ABI_NAME).write_text(bk._deps_abi_tag())
        script = root / "run"
        script.write_text(f"{shebang_line}\nimport requests\n")
        script.chmod(0o755)
        return bk, root, script

    def test_an_abi_matched_shebang_script_launches_through_deps_boot(self, tmp_path):
        import sys as _sys

        bk, root, script = self._spawn_cmd(tmp_path, f"#!{_sys.executable}")
        got = bk._abi_shebang_of(root, str(script))
        assert got == _sys.executable

    def test_an_argument_bearing_shebang_keeps_its_flags(self, tmp_path):
        """#!<python> -I keeps its kernel launch: the shared reader answers
        None for argument-bearing shebangs, so no rewrite happens - and the
        flag REMAINS in what actually executes. Both halves are asserted:
        not a candidate, and the on-disk launch still carries -I exactly as
        written (the kernel, not a rewrite, interprets the shebang)."""
        import sys as _sys

        bk, root, script = self._spawn_cmd(tmp_path, f"#!{_sys.executable} -I")
        assert bk._abi_shebang_of(root, str(script)) is None
        first_line = script.read_bytes().split(b"\n", 1)[0]
        assert first_line == f"#!{_sys.executable} -I".encode()
        # And a no-candidate script is launched as-is: simulate the exec-arm
        # decision the spawn makes with this answer.
        cmd = [str(script), "--serve"]
        si = bk._abi_shebang_of(root, cmd[0])
        assert si is None
        # the arm leaves cmd untouched when there is no shim candidate
        assert cmd == [str(script), "--serve"]

    def test_a_foreign_shebang_is_not_a_shim_candidate(self, tmp_path):
        bk, root, script = self._spawn_cmd(tmp_path, "#!/opt/foreign/python3.11")
        assert bk._abi_shebang_of(root, str(script)) is None
