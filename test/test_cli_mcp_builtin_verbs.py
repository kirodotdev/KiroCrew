"""Tests for the gated ``mcp-<builtin>`` CLI verbs.

``_BUILTIN_NAMES`` is shared between HTTP route registration (every builtin)
and MCP-verb registration (only builtins that ship an ``mcp_server`` module).
The risk this file pins: a verb registered for a module-less builtin dies with
a raw ``ModuleNotFoundError`` traceback when invoked, and every NEW builtin
re-adds such a verb silently.
"""

import sys
import types

import pytest

from kiro_crew import cli


def _run_cli(monkeypatch, tmp_path, argv):
    """Drive ``kirocrew <argv>`` through the real ``main()`` in isolation."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "boot_platform", lambda *_a, **_k: None)
    # _setup_cli_logging attaches a file handler under tmp_path to the global
    # logger; the retained open file blocks Windows cleanup and accumulates
    # handlers across tests.
    monkeypatch.setattr(cli, "_setup_cli_logging", lambda *_a, **_k: None)
    monkeypatch.setattr(sys, "argv", ["kirocrew", *argv])
    cli.main()


#: A built-in package name no shipped app uses, for :func:`served_builtin`.
_SERVED = "verb_fixture"
#: The same for :func:`moduleless_builtin`.
_MODULELESS = "no_verb_fixture"


@pytest.fixture
def served_builtin(monkeypatch, tmp_path) -> str:
    """A built-in package that ships an ``mcp_server`` module, beside the shipped ones.

    No shipped built-in ships one, and the gate is generic, so the case that earns a
    verb is a package planted on the built-ins' search path. The probe walks the
    filesystem, so planting it imports nothing.
    """
    root = tmp_path / "builtins"
    package = root / _SERVED
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "mcp_server.py").write_text("def run_mcp_server():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(cli._builtins_pkg, "__path__", [*cli._builtins_pkg.__path__, str(root)])
    monkeypatch.setattr(cli, "_BUILTIN_NAMES", [*cli._BUILTIN_NAMES, _SERVED])
    return _SERVED


@pytest.fixture
def moduleless_builtin(monkeypatch, tmp_path) -> str:
    """A built-in package with no ``mcp_server`` module, planted the same way."""
    root = tmp_path / "moduleless"
    (root / _MODULELESS).mkdir(parents=True)
    (root / _MODULELESS / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(cli._builtins_pkg, "__path__", [*cli._builtins_pkg.__path__, str(root)])
    monkeypatch.setattr(cli, "_BUILTIN_NAMES", [*cli._BUILTIN_NAMES, _MODULELESS])
    return _MODULELESS


class TestPredicate:
    def test_a_builtin_that_ships_a_server_module_resolves(self, served_builtin):
        assert cli._builtin_mcp_server_available(served_builtin) is True

    def test_a_moduleless_builtin_does_not_resolve(self, moduleless_builtin):
        """A package that exists and ships no ``mcp_server`` module earns no verb."""
        assert cli._builtin_mcp_server_available(moduleless_builtin) is False

    def test_missing_parent_package_returns_false_instead_of_raising(self):
        """A name with no package under ``apps/builtins`` resolves to False."""
        assert cli._builtin_mcp_server_available("no_such_builtin_xyz") is False

    def test_probing_does_not_import_builtin_packages(self, served_builtin, moduleless_builtin):
        """Resolution must not EXECUTE app packages: each builtin's
        ``__init__`` pulls in its backend routes, and the probe must stay a
        pure filesystem walk even on the invocations that do run it."""
        before = set(sys.modules)
        for name in (served_builtin, moduleless_builtin):
            cli._builtin_mcp_server_available(name)
        assert set(sys.modules) == before

    def test_non_mcp_invocations_do_not_probe(self, monkeypatch, tmp_path, capsys):
        """A command that names no ``mcp-*`` verb must not pay the probe at
        all — parser build on the gateway boot path stays free of filesystem
        work (registration precision is unobservable there: the verbs are
        hidden from help and dispatch cannot reach them)."""

        def _fail(_name):  # pragma: no cover - failure path
            raise AssertionError("probe ran on a non-mcp invocation")

        monkeypatch.setattr(cli, "_builtin_mcp_server_available", _fail)
        with pytest.raises(SystemExit) as excinfo:
            _run_cli(monkeypatch, tmp_path, ["--help"])
        assert excinfo.value.code == 0
        assert "usage" in capsys.readouterr().out


class TestParserRegistration:
    def test_a_served_builtins_verb_is_registered(
        self, monkeypatch, tmp_path, capsys, served_builtin
    ):
        """``kirocrew mcp-<name> --help`` parses: the verb exists."""
        with pytest.raises(SystemExit) as excinfo:
            _run_cli(monkeypatch, tmp_path, [f"mcp-{served_builtin}", "--help"])
        assert excinfo.value.code == 0
        assert f"mcp-{served_builtin}" in capsys.readouterr().out

    def test_moduleless_builtins_are_not_registered(
        self, monkeypatch, tmp_path, capsys, moduleless_builtin
    ):
        """A module-less builtin's verb is rejected by argparse, not registered."""
        name = moduleless_builtin
        with pytest.raises(SystemExit) as excinfo:
            _run_cli(monkeypatch, tmp_path, [f"mcp-{name}"])
        assert excinfo.value.code == 2
        assert "invalid choice" in capsys.readouterr().err

    def test_builtin_gaining_a_server_module_gains_the_verb(
        self, monkeypatch, tmp_path, capsys, moduleless_builtin
    ):
        """Registration is driven by the predicate: a builtin that starts
        resolving an ``mcp_server`` module is registered with no list edit."""
        name = moduleless_builtin
        real = cli._builtin_mcp_server_available
        monkeypatch.setattr(
            cli,
            "_builtin_mcp_server_available",
            lambda bname: True if bname == name else real(bname),
        )
        with pytest.raises(SystemExit) as excinfo:
            _run_cli(monkeypatch, tmp_path, [f"mcp-{name}", "--help"])
        assert excinfo.value.code == 0
        assert f"mcp-{name}" in capsys.readouterr().out


class TestDispatch:
    def test_verb_delegates_to_the_shared_app_mcp_helper(
        self, monkeypatch, tmp_path, served_builtin
    ):
        """Dispatch is a delegation to ``_run_app_mcp_server`` — the ONE
        spelling of "import the builtin's mcp_server and run it or refuse
        cleanly", shared with the ``kirocrew app mcp <name>`` manifest path."""
        from kiro_crew import cli_commands

        calls: list[str] = []
        monkeypatch.setattr(cli_commands, "_run_app_mcp_server", calls.append)
        _run_cli(monkeypatch, tmp_path, [f"mcp-{served_builtin}"])
        assert calls == [served_builtin]

    def test_moduleless_dispatch_exits_with_clean_message(
        self, monkeypatch, tmp_path, capsys, moduleless_builtin
    ):
        """A module-less verb that reaches dispatch exits 1 with a one-line message.

        The real import runs the parent package's ``__init__`` and fills ``sys.modules``
        for this worker; the probe test snapshots inside itself, so that is harmless."""
        name = moduleless_builtin
        monkeypatch.setattr(cli, "_builtin_mcp_server_available", lambda _bname: True)
        with pytest.raises(SystemExit) as excinfo:
            _run_cli(monkeypatch, tmp_path, [f"mcp-{name}"])
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "has no MCP server" in err
        assert "Traceback" not in err

    def test_resolvable_builtin_runs_its_mcp_server(self, monkeypatch, tmp_path, served_builtin):
        """A registered verb reaches ``run_mcp_server()`` on the real module
        resolution path (import stubbed at the module seam)."""
        from kiro_crew import cli_commands

        ran = {"hit": False}
        stub = types.SimpleNamespace(run_mcp_server=lambda: ran.__setitem__("hit", True))
        real_import = cli_commands.importlib.import_module

        def stubbing_import(module, *a, **k):
            if module == f"kiro_crew.apps.builtins.{served_builtin}.mcp_server":
                return stub
            return real_import(module, *a, **k)

        monkeypatch.setattr(
            cli_commands,
            "importlib",
            types.SimpleNamespace(
                **{**vars(cli_commands.importlib), "import_module": stubbing_import}
            ),
        )
        _run_cli(monkeypatch, tmp_path, [f"mcp-{served_builtin}"])
        assert ran["hit"] is True
