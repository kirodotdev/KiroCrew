"""The Dev Fleet copy reaches Kiro Crew's public backend SDK through ``_host.py`` only.

``_host`` names ``kiro_crew.apps.backend_sdk`` by its one spelling and hands each name
in ``SDK_NAMES`` to the module that imports it, as that module once imported it from a
private Kiro Crew module. So: every name a copy module takes from ``_host`` is in
``SDK_NAMES``; each is published by the pinned SDK at or below ``REQUIRED_SDK_LEVEL``
and is the gateway's own object; ``_host`` imports no ``kiro_crew`` module outside the
copy's own package; and a name the gateway does not provide is refused rather than
replaced.

The copy spells the app's relative imports absolutely (``kiro_crew.apps.builtins.
dev_fleet.<module>``), and it still reads a few core modules the app carries its own
copy of: ``loop_lock``, ``shell_quoting``, ``_facade_mirror``,
``gateway_cutover.leases``, ``dashboard.handlers._shared.read_bounded_json`` and the
values ``_vendored`` takes from Kiro Crew. A scan below that one of those trips names it
as an exact allowance, and nothing else passes.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from dev_fleet_host_fixtures import audit_rows_fixture  # noqa: F401 - fixture
from dev_fleet_host_fixtures import gateway_ctx_fixture  # noqa: F401 - fixture

from kiro_crew.apps.builtins.dev_fleet import _host

BACKEND = Path(_host.__file__).parent
_HOST_FILE = BACKEND / "_host.py"
_HOST_NAME = re.compile(r"kiro_crew(\.[A-Za-z_]+)*")
#: The copy's own package: an import of it is the app's relative import.
_PACKAGE = _host.__name__.rpartition(".")[0]


def _own_module(module: str) -> bool:
    return module == _PACKAGE or module.startswith(_PACKAGE + ".")


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _docstrings(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _names_taken_from_host(tree: ast.Module) -> set[str]:
    """Every name a module takes from ``_host``: imported, or read off an alias of it.

    The app's ``from ._host import`` and ``from . import _host`` are the copy's
    ``from <package>._host import`` and ``from <package> import _host``."""
    taken: set[str] = set()
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level not in (0, 1):
            continue
        relative = node.level == 1
        if node.module == ("_host" if relative else _host.__name__):
            taken |= {alias.name for alias in node.names}
        elif node.module == (None if relative else _PACKAGE):
            aliases |= {a.asname or a.name for a in node.names if a.name == "_host"}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
        ):
            taken.add(node.attr)
    return taken


def _names_host_requires() -> set[str]:
    """The SDK names ``_host`` asks for itself, as ``require_sdk("<name>")`` or ``sdk(...)``."""
    asked: set[str] = set()
    for node in ast.walk(_tree(_HOST_FILE)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("require_sdk", "sdk")
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            asked.add(node.args[0].value)
    return asked


def _host_own_names() -> set[str]:
    """The names ``_host`` defines itself, which are not SDK names."""
    own: set[str] = set()
    for node in _tree(_HOST_FILE).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            own.add(node.name)
        elif isinstance(node, ast.Assign):
            own |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            own.add(node.target.id)
    return own


def test_every_name_the_backend_takes_from_host_is_listed():
    seen: set[str] = set()
    for path in sorted(BACKEND.glob("*.py")):
        if path == _HOST_FILE:
            continue
        for name in _names_taken_from_host(_tree(path)) - _host_own_names():
            assert name in _host.SDK_NAMES, (name, path.name)
            seen.add(name)
    for name in _names_host_requires():
        assert name in _host.SDK_NAMES, (name, _HOST_FILE.name)
        seen.add(name)
    assert seen == set(_host.SDK_NAMES), "SDK_NAMES lists a name no module uses"


def test_every_sdk_name_is_published_at_the_required_level():
    from kiro_crew.apps import backend_sdk

    levels = backend_sdk._EXPORT_LEVELS
    default = backend_sdk.BACKEND_SDK_LEVEL
    assert len(set(_host.SDK_NAMES)) == len(_host.SDK_NAMES)
    for name in _host.SDK_NAMES:
        assert name in backend_sdk._LAZY_EXPORTS, name
        assert levels.get(name, default) <= _host.REQUIRED_SDK_LEVEL, name
    for keyword, level in _host.SDK_KEYWORD_LEVELS.items():
        assert level <= _host.REQUIRED_SDK_LEVEL, keyword
        assert backend_sdk._KEYWORD_LEVELS.get(keyword, level) == level, keyword
    for form, level in _host.CLI_LEVELS.items():
        assert level <= _host.REQUIRED_SDK_LEVEL, form
    for field, level in _host.ROUTE_LEVELS.items():
        assert level <= _host.REQUIRED_SDK_LEVEL, field
    published = [levels.get(n, default) for n in _host.SDK_NAMES]
    stated = [
        *_host.SDK_KEYWORD_LEVELS.values(),
        *_host.CLI_LEVELS.values(),
        *_host.ROUTE_LEVELS.values(),
        *_host.SEAM_LEVELS.values(),
    ]
    assert max(published + stated) == _host.REQUIRED_SDK_LEVEL
    assert backend_sdk.SDK_LEVEL >= _host.REQUIRED_SDK_LEVEL


#: Every ``kirocrew pod`` argv the app runs, with the values the pinned parser must read.
_LIMITS = {"memory": "8G", "cpu": "400%"}
_POD_FORMS = (
    (
        "up wt --json --memory 8G --cpu 400% --env=K=V --checkout /w --no-token",
        {"json": True, **_LIMITS, "env": ["K=V"], "checkout": "/w", "no_token": True},
    ),
    ("restart wt --json --memory 8G --cpu 400%", {"json": True, **_LIMITS}),
    ("down wt --expect-checkout /w", {"expect_checkout": "/w"}),
    (
        "down wt --json --expect-checkout /w",
        {"json": True, "expect_checkout": "/w", "expect_missing": False},
    ),
    (
        "down wt --json --expect-checkout /w --expect-missing",
        {"json": True, "expect_checkout": "/w", "expect_missing": True},
    ),
    ("status wt --json", {"json": True}),
    ("logs wt --json -n 7", {"json": True, "lines": 7}),
    ("ls --json", {"json": True, "orphans": False, "usage": False}),
    ("ls --json --usage", {"json": True, "orphans": False, "usage": True}),
    ("ls --json --orphans", {"json": True, "orphans": True, "usage": False}),
    ("ls --json --orphans --usage", {"json": True, "orphans": True, "usage": True}),
    ("provision wt", {"venv_only": False}),
)


def test_each_pod_cli_form_parses_at_the_pin():
    """Each ``kirocrew pod`` form the app runs is one the pinned CLI accepts.

    The level says when a form was published; this says the pin really has it, so a
    flag renamed or dropped in Kiro Crew fails here instead of as argparse's exit 2
    on every start or fleet refresh. Each form a level is stated for is one run.
    """
    import argparse

    from kiro_crew import cli_parser_admin

    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    for form, want in _POD_FORMS:
        args = vars(parser.parse_args(["pod", *form.split()]))
        assert (args["command"], args["pod_action"]) == ("pod", form.split()[0]), form
        assert args.get("name", "wt") == "wt", form
        assert {key: args.get(key, "<absent>") for key in want} == want, form
    for stated in _host.CLI_LEVELS:
        verb, *flags = stated.split()[1:]
        assert any(f.split()[0] == verb and {*flags} <= {*f.split()} for f, _ in _POD_FORMS)


def test_the_hook_scans_take_the_git_keyword():
    """``git=`` (level 70) is the keyword both scans pass, the git the real call runs."""
    from kiro_crew.apps import backend_sdk

    assert set(_host.SDK_KEYWORD_LEVELS) == {"git", "refresh"}
    for name in ("git_hook_disable_args", "git_hook_disable_args_async"):
        param = inspect.signature(getattr(backend_sdk, name)).parameters["git"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY, name


def test_the_node_search_takes_the_refresh_keyword():
    """``refresh=`` (level 72) is the keyword the toolchain's invalidation passes. The
    SDK's own table leaves it out, as it does ``git``, so it is stated here."""
    from kiro_crew.apps import backend_sdk

    param = inspect.signature(backend_sdk.node_bin_dirs).parameters["refresh"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert "refresh" not in backend_sdk._KEYWORD_LEVELS


def test_the_install_reads_are_the_sdks():
    """Which package runs, the frontend build argv and the CLI argv are the SDK's.

    No copy module imports the ``kiro_crew`` package itself, its Node search or
    its frontend module, or hands a child a program that imports the frontend.
    """
    from kiro_crew.apps import backend_sdk
    from kiro_crew.apps.builtins.dev_fleet import (
        fleet_state,
        live_checkout,
        repository,
        runtime,
        worktree_ops_sync,
    )

    for module in (fleet_state, live_checkout, repository):
        assert module.running_package_dir is backend_sdk.running_package_dir, module.__name__
    assert worktree_ops_sync.frontend_build_argv is backend_sdk.frontend_build_argv
    assert runtime.isolated_python_argv is backend_sdk.isolated_python_argv
    assert runtime.node_bin_dirs is backend_sdk.node_bin_dirs
    for path in sorted(BACKEND.glob("*.py")):
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
                assert not names & {"kiro_crew", "kiro_crew.env", "kiro_crew.frontend"}, path
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module not in ("kiro_crew.env", "kiro_crew.frontend"), path
                if node.module == "kiro_crew":
                    assert not {"env", "frontend"} & {a.name for a in node.names}, path
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "kiro_crew.frontend" not in node.value, path


#: The Kiro Crew modules behind the gateway's service facts. The backend reads those
#: facts from the ``service`` object of the pointer read (level 78), so it imports none
#: of them, and nothing in it asks the sandbox whether it is confined.
_SERVICE_INTERNALS = (
    "kiro_crew.cli_server_stop",
    "kiro_crew.config.loader",
    "kiro_crew.gateway_cutover.plan",
    "kiro_crew.gateway_cutover.service",
    "kiro_crew.gateway_service_facts",
    "kiro_crew.instances",
    "kiro_crew.pod.launchd",
    "kiro_crew.service",
)


def _imported_modules(node: ast.AST) -> list[str]:
    """Every dotted module (or module member) an import *node* names; none for others."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
    return []


def test_the_backend_reads_no_service_internals():
    for path in sorted(BACKEND.glob("*.py")):
        for node in ast.walk(_tree(path)):
            for module in _imported_modules(node):
                assert not any(
                    module == banned or module.startswith(banned + ".")
                    for banned in _SERVICE_INTERNALS
                ), (module, path.name)
        assert "agent_confinement_evidence" not in path.read_text(encoding="utf-8"), path.name


#: The one dashboard read the copy keeps: the gateway routes' bounded body read, which
#: the app carries as its own ``request_body``.
_DASHBOARD_READS = {
    ("gateway_routes.py", "kiro_crew.dashboard.handlers._shared"),
    ("gateway_routes.py", "kiro_crew.dashboard.handlers._shared.read_bounded_json"),
}


def test_the_backend_imports_no_dashboard_module():
    """The dashboard's handlers are private Kiro Crew code that a release may move: the
    worktree route's git runner is reached through the backend SDK's ``run_git_isolated``,
    so no copy module imports a ``kiro_crew.dashboard`` module but the one bounded body
    read, exactly."""
    found: set[tuple[str, str]] = set()
    for path in sorted(BACKEND.glob("*.py")):
        for node in ast.walk(_tree(path)):
            for module in _imported_modules(node):
                if module == "kiro_crew.dashboard" or module.startswith("kiro_crew.dashboard."):
                    found.add((path.name, module))
    assert found == _DASHBOARD_READS


#: What the grant card read before the gateway asked for it
#: (``ctx.lifecycle.request_host_exec_grant``): the grant writer, the record lock and
#: governance read, the dashboard's tab key, the event log and the shared decisions.
_GRANT_CARD_INTERNALS = (
    "kiro_crew.apps.host_exec_grants",
    "kiro_crew.apps.manager",
    "kiro_crew.dashboard.chat_utils_slots",
    "kiro_crew.sel",
    "kiro_crew.shared_crew",
)


#: The one grant-module read the copy keeps: ``_vendored`` takes the grant folder's
#: name, a value, where the app carries its own copy of it.
_GRANT_VALUES = {
    ("_vendored.py", "kiro_crew.apps.host_exec_grants"),
    ("_vendored.py", "kiro_crew.apps.host_exec_grants.GRANTS_LEAF"),
}


def test_the_backend_asks_for_its_grant_through_the_context_only():
    """No module writes the grant, raises a card or reads the dashboard state itself."""
    found: set[tuple[str, str]] = set()
    for path in sorted(BACKEND.glob("*.py")):
        for node in ast.walk(_tree(path)):
            for module in _imported_modules(node):
                if any(
                    module == banned or module.startswith(banned + ".")
                    for banned in _GRANT_CARD_INTERNALS
                ):
                    found.add((path.name, module))
            if isinstance(node, ast.Attribute):
                assert node.attr != "request_approval", path.name
                assert not (
                    node.attr == "app"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "request"
                ), path.name
    assert found == _GRANT_VALUES
    vendored = _tree(BACKEND / "_vendored.py")
    taken = {
        alias.name
        for node in ast.walk(vendored)
        if isinstance(node, ast.ImportFrom) and node.module == "kiro_crew.apps.host_exec_grants"
        for alias in node.names
    }
    assert taken == {"GRANTS_LEAF"}
    from kiro_crew.apps.builtins.dev_fleet import _vendored

    assert isinstance(_vendored.GRANTS_LEAF, str), "a value, never the grant writer"


def test_the_checkout_layout_is_the_running_packages():
    """A managed checkout's package folder is named after the running package's own."""
    from kiro_crew.apps import backend_sdk
    from kiro_crew.apps.builtins.dev_fleet import repository

    name = backend_sdk.running_package_dir().name
    assert repository._package_dir_name() == name
    assert repository._checkout_static_dist("/c") == Path("/c", "src", name, "static", "dist")


def test_each_name_is_the_gateways_own_object():
    from kiro_crew.apps import backend_sdk

    for name in _host.SDK_NAMES:
        assert getattr(_host, name) is getattr(backend_sdk, name), name


def test_host_imports_no_kiro_crew_module_and_names_only_the_sdk():
    """``_host`` imports no Kiro Crew module but its own package's (the app's ``from
    ._vendored import``), and names the SDK by one spelling."""
    tree = _tree(_HOST_FILE)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] != "kiro_crew" for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            assert node.module.split(".")[0] != "kiro_crew" or _own_module(node.module), node.module
    allowed = _docstrings(tree)
    strays = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _HOST_NAME.fullmatch(node.value)
        and id(node) not in allowed
    ]
    assert strays == [_host.SDK]


def test_a_name_outside_the_list_is_not_served():
    with pytest.raises(AttributeError):
        getattr(_host, "no_such_name")  # noqa: B009 - the access IS the assertion
    assert _host.sdk("no_such_name") is None
    with pytest.raises(_host.HostUnavailable, match=r"backend_sdk\.no_such_name"):
        _host.require_sdk("no_such_name")


def test_an_sdk_older_than_the_required_level_provides_nothing(monkeypatch):
    from kiro_crew.apps import backend_sdk

    monkeypatch.setattr(backend_sdk, "SDK_LEVEL", _host.REQUIRED_SDK_LEVEL - 1)
    assert [_host.sdk(name) for name in _host.SDK_NAMES] == [None] * len(_host.SDK_NAMES)
    with pytest.raises(_host.HostUnavailable, match=r"backend_sdk\.read_json_or"):
        _host.read_json_or  # noqa: B018 - the access IS the assertion


def test_without_the_package_every_name_is_refused(monkeypatch):
    monkeypatch.setattr(_host, "SDK", "kc_dev_fleet_no_such_package.backend_sdk")
    assert [_host.sdk(name) for name in _host.SDK_NAMES] == [None] * len(_host.SDK_NAMES)
    with pytest.raises(_host.HostUnavailable):
        _host.require_sdk("read_json_or")


def test_a_false_constant_is_provided_not_missing(monkeypatch):
    """``IS_WINDOWS`` is ``False`` off Windows: a present name, never a refusal."""
    from kiro_crew.apps import backend_sdk

    monkeypatch.setattr(backend_sdk, "IS_WINDOWS", False)
    assert _host.require_sdk("IS_WINDOWS") is False


class _Raising:
    name = _host.APP_NAME
    sdk_level = _host.REQUIRED_SDK_LEVEL

    @property
    def broken(self):
        raise RuntimeError("seam failed")


class _Nameless:
    sdk_level = _host.REQUIRED_SDK_LEVEL
    data_home = "/data/crew"

    @property
    def name(self):
        raise RuntimeError("no name")


def _own(**fields):
    return SimpleNamespace(name=_host.APP_NAME, **fields)


def test_seam_reads_the_bound_context_at_its_level(monkeypatch):
    monkeypatch.setattr(_host, "_ctx", None)
    assert _host.seam("data_home") is None, "no context is bound until the hooks bind one"

    ctx = _own(sdk_level=_host.REQUIRED_SDK_LEVEL, data_home="/data/crew")
    _host.bind(ctx)
    assert _host.seam("data_home") == "/data/crew"
    assert _host.seam("data_home", level=_host.REQUIRED_SDK_LEVEL + 1) is None
    assert _host.seam("absent") is None

    _host.bind(_own(sdk_level=True, data_home="/data/crew"))
    assert _host.seam("data_home", level=1) is None, "a bool is not a level"

    _host.bind(_Raising())
    assert _host.seam("broken") is None


def test_the_pods_seam_is_read_at_its_level(monkeypatch, gateway_ctx):
    """``ctx.pods`` is the bound context's own at level 79, and nothing below it."""
    assert _host.SEAM_LEVELS["pods"] == 79
    assert gateway_ctx.pods is not None, "the manifest declares permissions.pods"
    assert _host.pods() is gateway_ctx.pods

    offered = object()
    monkeypatch.setattr(_host, "_ctx", _own(sdk_level=78, pods=offered))
    assert _host.pods() is None, "a gateway below level 79 offers no pod seam"
    monkeypatch.setattr(_host, "_ctx", _own(sdk_level=79, pods=offered))
    assert _host.pods() is offered
    monkeypatch.setattr(_host, "_ctx", None)
    assert _host.pods() is None, "the spawned backend has no context bound"


@pytest.mark.parametrize(
    "ctx",
    [
        None,
        SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL, data_home="/data/crew"),
        SimpleNamespace(name="md-notebook", sdk_level=_host.REQUIRED_SDK_LEVEL, data_home="/x"),
        _Nameless(),
    ],
    ids=["none", "unnamed", "another-app", "unreadable-name"],
)
def test_bind_takes_only_this_apps_own_context(monkeypatch, gateway_ctx, ctx):
    """A context the gateway built for another app, or none, binds nothing."""
    monkeypatch.setattr(_host, "_ctx", gateway_ctx)
    _host.bind(ctx)
    assert _host._ctx is None
    assert _host.seam("data_home", level=0) is None


@pytest.mark.asyncio
async def test_each_hook_binds_the_context_the_gateway_hands_it(monkeypatch, tmp_path):
    """The routes hook, the startup hook and each route call bind the gateway's context
    before any app code runs; the route adapter hands it on."""
    from kiro_crew.apps.builtins.dev_fleet import gateway_hooks, pod_trust, thread_pool
    from kiro_crew.apps.context import build_app_context

    handed = build_app_context(_host.APP_NAME, tmp_path / "handed")
    monkeypatch.setattr(_host, "_ctx", None)
    gateway_hooks.register_routes(handed)
    assert _host._ctx is handed

    async def _baseline() -> None:
        assert _host._ctx is handed, "bound before the startup work reads it"

    monkeypatch.setattr(pod_trust, "ensure_baseline", _baseline)
    monkeypatch.setattr(thread_pool, "start_blocking_executor", lambda: None)
    monkeypatch.setattr(_host, "_ctx", None)
    await gateway_hooks.on_startup(handed)
    assert _host._ctx is handed

    seen: list[object] = []

    async def _route(request):
        seen.append(_host._ctx)
        return "answered"

    adapted = gateway_hooks._adapt(_route)
    monkeypatch.setattr(_host, "_ctx", None)
    assert await adapted(object(), handed) == "answered"
    assert (
        await adapted(object(), build_app_context("md-notebook", tmp_path / "other")) == "answered"
    )
    assert seen == [handed, None]


def _pinned_context_seam_levels(table: str = "_CONTEXT_SEAMS") -> dict[str, int]:
    """*table* of this checkout's ``scripts/adoption_pin.py``, which the copy ships beside."""
    script = Path(__file__).resolve().parents[1] / "scripts" / "adoption_pin.py"
    for node in _tree(script).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == table for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"adoption_pin.py has no {table} table")


def test_each_context_seam_is_published_at_its_level(gateway_ctx):
    """Every seam the gateway side reads is on a real context, at the level the pin's
    adoption tool lists, and at or below the app's required level."""
    pinned = _pinned_context_seam_levels()
    pinned_methods = _pinned_context_seam_levels("_CONTEXT_SEAM_METHODS")
    for name, level in _host.SEAM_LEVELS.items():
        assert level <= _host.REQUIRED_SDK_LEVEL, name
        owner, _, method = name.partition(".")
        seam = getattr(gateway_ctx, owner)
        assert seam is not None, name
        if method:
            assert callable(getattr(seam, method)), name
            if name in pinned_methods:
                assert pinned_methods[name] == level, name
        elif owner in pinned:
            assert pinned[owner] == level, name
        else:
            assert level <= 1, f"{name} is not in the pin's table, so it predates level 2"
    assert gateway_ctx.sdk_level >= max(_host.SEAM_LEVELS.values())


def test_the_lifecycle_reads_answer_for_this_apps_own_name(monkeypatch):
    from kiro_crew.apps import host_exec_grants, manager

    asked: list[tuple[str, str]] = []

    def _granted(name):
        asked.append(("granted", name))
        return True

    def _enabled(name):
        asked.append(("enabled", name))
        return True

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", _granted)
    monkeypatch.setattr(manager, "is_app_enabled", _enabled)
    assert _host.host_exec_granted() is True
    assert _host.is_enabled() is True
    assert asked == [("granted", "dev-fleet"), ("enabled", "dev-fleet")]

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: 1)
    assert _host.host_exec_granted() is False, "only a True answer is a grant"


@pytest.mark.asyncio
async def test_with_no_context_every_gate_refuses(monkeypatch):
    """The spawned backend binds none, and a gateway that handed none binds none."""
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.apps import host_exec_grants, manager

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: True)
    monkeypatch.setattr(manager, "is_app_enabled", lambda name: True)
    monkeypatch.setattr(_host, "_ctx", None)
    request = make_mocked_request("POST", "/api/apps/dev-fleet/pod/up")
    request["internal_auth"] = True
    request["app"] = ""
    request["user"] = "owner"

    assert _host.host_exec_granted() is False
    assert _host.is_enabled() is False
    assert _host.is_local_internal_caller(request) is False

    refused = await _host.require_owner(request, "dev_fleet_pod_token")
    assert refused is not None and refused.status == 403
    assert json.loads(refused.body) == {
        "error": "owner authorization required",
        "code": "owner_only",
    }
    async with _host.checkout_start_reservation("/wt/a") as reserved:
        assert reserved is False
    asked = await _host.request_host_exec_grant(request, text="t", purpose="p", wait_secs=0)
    assert asked == ""


@pytest.mark.asyncio
async def test_a_gate_whose_seam_raises_refuses(monkeypatch, gateway_ctx):
    def _boom(*_a, **_k):
        raise RuntimeError("seam failed")

    monkeypatch.setattr(gateway_ctx, "is_local_internal_caller", _boom)
    monkeypatch.setattr(gateway_ctx.lifecycle, "is_enabled", _boom)
    monkeypatch.setattr(gateway_ctx.lifecycle, "host_exec_granted", _boom)
    monkeypatch.setattr(gateway_ctx.lifecycle, "request_host_exec_grant", _boom)
    assert _host.is_local_internal_caller(object()) is False
    assert _host.is_enabled() is False
    assert _host.host_exec_granted() is False
    asked = await _host.request_host_exec_grant(object(), text="t", purpose="p", wait_secs=0)
    assert asked == ""


@pytest.mark.asyncio
async def test_the_grant_ask_is_the_contexts(monkeypatch, gateway_ctx):
    """The ask is the context's own, and only its two answers come back."""
    seen: list[tuple[object, str, str, float]] = []
    answers: list[object] = ["granted", "asked", True, "x"]

    async def _ask(request, *, text, purpose, wait_secs):
        seen.append((request, text, purpose, wait_secs))
        return answers[len(seen) - 1]

    monkeypatch.setattr(gateway_ctx.lifecycle, "request_host_exec_grant", _ask)
    request = object()
    got = [
        await _host.request_host_exec_grant(request, text="t", purpose="p", wait_secs=5)
        for _ in answers
    ]
    assert got == ["granted", "asked", "", ""]
    assert seen == [(request, "t", "p", 5)] * 4


@pytest.mark.asyncio
async def test_the_owner_gate_is_the_contexts(monkeypatch, gateway_ctx):
    """``require_owner`` is the context's own, with the operation the app names."""
    seen: list[str] = []
    refusal = object()

    async def _gate(request, operation):
        seen.append(operation)
        return refusal

    monkeypatch.setattr(gateway_ctx, "require_owner", _gate)
    assert await _host.require_owner(object(), "dev_fleet_pod_token") is refusal
    assert seen == ["dev_fleet_pod_token"]


def test_the_local_caller_gate_is_the_contexts(monkeypatch, gateway_ctx):
    seen: list[object] = []
    request = object()

    def _check(req):
        seen.append(req)
        return True

    monkeypatch.setattr(gateway_ctx, "is_local_internal_caller", _check)
    assert _host.is_local_internal_caller(request) is True
    assert seen == [request]
    monkeypatch.setattr(gateway_ctx, "is_local_internal_caller", lambda req: 1)
    assert _host.is_local_internal_caller(request) is False, "only a True answer admits"


@pytest.mark.asyncio
async def test_the_checkout_start_reservation_is_the_contexts(monkeypatch, tmp_path):
    """An agent's pod start is held in Kiro Crew's own lease registry, through the
    context, and only with this app's approved exact entry for the lease route."""
    from kiro_crew.apps import core_route_grants
    from kiro_crew.gateway_cutover import cutover, leases

    path = str(tmp_path / "wt")
    asked: list[tuple[str, str]] = []

    def _holds(name, route):
        asked.append((name, route))
        return granted

    monkeypatch.setattr(core_route_grants, "app_holds_exact_entry", _holds)
    granted = False
    async with _host.checkout_start_reservation(path) as reserved:
        assert reserved is False, "without the approved entry nothing is held"
        assert not leases._POD_STARTS
    assert asked == [("dev-fleet", "/api/gateway/live-target/removal-lease")]

    granted = True
    async with _host.checkout_start_reservation(path) as reserved:
        assert reserved is True
        assert leases._POD_STARTS, "the start is recorded in the gateway's registry"
        assert cutover.acquire_removal_lease(path) is None, "a removal lease is refused"
    assert not leases._POD_STARTS, "the record goes with the block"

    token = cutover.acquire_removal_lease(path)
    assert token is not None
    async with _host.checkout_start_reservation(path) as reserved:
        assert reserved is False, "a start is refused while a removal lease names the checkout"
    leases.release_removal_lease(token)


def test_the_data_home_is_the_contexts_and_the_spawns_without_one(monkeypatch, tmp_path):
    """The gateway's data home at each call: ``ctx.data_home`` in the gateway, and the
    ``KIROCREW_HOME`` the spawn sets where no context is bound."""
    from kiro_crew.config.paths import config_dir

    home = tmp_path / "relocated-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    assert _host.data_home() == Path(config_dir()) == home.resolve()
    monkeypatch.setattr(_host, "_ctx", None)
    assert _host.data_home() == home.resolve()


def test_redaction_keeps_the_text_of_the_sdks_outbound_pass(monkeypatch):
    from kiro_crew.apps.builtins.dev_fleet import runtime

    seen: list[str] = []

    def _outbound(text: str) -> SimpleNamespace:
        seen.append(text)
        return SimpleNamespace(text=f"<{text}>", credentials_removed=0, urls_removed=0)

    monkeypatch.setattr(runtime, "scrub_outbound", _outbound)
    assert runtime._redact("abc") == "<abc>"
    assert seen == ["abc"]


def test_audit_rows_are_attributed_to_this_app(monkeypatch):
    """The SDK writer mints the attribution: ``app:dev-fleet``, the operation prefixed."""
    from kiro_crew.apps import audit_sdk
    from kiro_crew.apps.builtins.dev_fleet import runtime

    rows: list[dict] = []

    class _Log:
        def log_api_access(self, **kw):
            rows.append(kw)

    monkeypatch.setattr(audit_sdk, "sel", lambda: _Log())
    runtime._audit().record("dev_fleet_sync", "denied", resources="wt", error="dirty")
    assert rows == [
        {
            "caller": "app:dev-fleet",
            "operation": "dev-fleet.dev_fleet_sync",
            "outcome": "denied",
            "source": "app",
            "resources": "wt",
            "error": "dirty",
        }
    ]


def test_the_gateway_side_audit_rows_are_attributed_to_this_app(monkeypatch, audit_rows):
    """``_host.audit`` writes through ``ctx.audit``, and through ``audit_log`` with no
    context bound: the same row either way, never raised."""
    expected = {
        "caller": "app:dev-fleet",
        "operation": "dev-fleet.dev_fleet_pod_token",
        "outcome": "denied",
        "source": "app",
        "resources": "/api/apps/dev-fleet/pod-token",
        "error": "refused",
    }
    _host.audit(
        "dev_fleet_pod_token", "denied", resources="/api/apps/dev-fleet/pod-token", error="refused"
    )
    monkeypatch.setattr(_host, "_ctx", None)
    _host.audit(
        "dev_fleet_pod_token", "denied", resources="/api/apps/dev-fleet/pod-token", error="refused"
    )
    assert audit_rows == [expected, expected]


def test_a_failed_audit_write_never_raises(monkeypatch, gateway_ctx):
    def _boom(*_a, **_k):
        raise RuntimeError("log unwritable")

    monkeypatch.setattr(gateway_ctx.audit, "record", _boom)
    _host.audit("dev_fleet_pod_token", "denied")


def test_the_scrub_is_the_contexts_outbound_pass(monkeypatch, gateway_ctx):
    from kiro_crew.apps import backend_sdk

    seen: list[tuple[str, str]] = []

    def _pass(label):
        def _outbound(text):
            seen.append((label, text))
            return SimpleNamespace(text=f"<{text}>", credentials_removed=0, urls_removed=0)

        return _outbound

    monkeypatch.setattr(gateway_ctx, "scrub", SimpleNamespace(outbound=_pass("ctx")))
    monkeypatch.setattr(backend_sdk, "scrub_outbound", _pass("sdk"))
    assert _host.scrub("abc") == "<abc>"
    monkeypatch.setattr(_host, "_ctx", None)
    assert _host.scrub("def") == "<def>"
    assert seen == [("ctx", "abc"), ("sdk", "def")]


def test_the_scrub_finishes_through_the_active_policy(monkeypatch):
    """The outbound pass hands the baseline's output to the active policy's own
    ``redact_via_context``, so an edition companion's patterns apply, bound or not."""
    from kiro_crew.apps import scrub_sdk

    seen: list[str] = []

    def _policy(text):
        seen.append(text)
        return text.replace("companion-only", "[REDACTED]")

    monkeypatch.setattr(scrub_sdk, "_redact_via_context", _policy)
    assert _host.scrub("a companion-only pattern") == "a [REDACTED] pattern"
    monkeypatch.setattr(_host, "_ctx", None)
    assert _host.scrub("a companion-only pattern") == "a [REDACTED] pattern"
    assert seen == ["a companion-only pattern"] * 2


def test_the_scrub_removes_at_least_what_the_former_passes_removed():
    """``agent_tools`` once ran ``redact_via_context`` over its answers and the two
    baseline passes over a refusal; whatever either removed, the scrub removes."""
    from kiro_crew.platform import redact_via_context
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls
    from kiro_crew.testing.synthetic_credentials import (
        SAMPLE_AWS_SECRET,
        SAMPLE_SLACK_BOT_TOKEN,
        github_classic,
    )

    token = github_classic()
    password = "s3cretpassword"
    secrets = [token, SAMPLE_SLACK_BOT_TOKEN, SAMPLE_AWS_SECRET, password]
    texts = [
        f"pod up 'w' failed: the pod answered with {token}",
        f"slack refused {SAMPLE_SLACK_BOT_TOKEN} for this workspace",
        f"aws_secret_access_key = {SAMPLE_AWS_SECRET}",
        f"fetch https://example.invalid/x?access_token={token}&page=2 failed",
        f"postgres://user:{password}@db.example:5432/x",
    ]
    caught = 0
    for text in texts:
        answer = redact_via_context(text)
        refusal = redact_credentials(redact_exfiltration_urls(text)[0])[0]
        scrubbed = _host.scrub(text)
        for secret in secrets:
            if secret in text and (secret not in answer or secret not in refusal):
                caught += 1
                assert secret not in scrubbed, (text, secret)
    assert caught >= 3, "the samples are ones the former passes removed"


def test_the_pod_sync_and_command_spawns_are_prepared_by_the_sdk():
    from kiro_crew.apps import backend_sdk
    from kiro_crew.apps.builtins.dev_fleet import runtime, worktree_ops_pods, worktree_ops_sync

    for module in (runtime, worktree_ops_pods, worktree_ops_sync):
        assert module.sandboxed_argv_async is backend_sdk.sandboxed_argv_async
        for private in ("sandboxed_spawn_argv", "shielded_prepare_off_loop"):
            assert not hasattr(module, private), (module.__name__, private)


def test_the_git_hook_scans_are_the_sdks():
    from kiro_crew.apps import backend_sdk
    from kiro_crew.apps.builtins.dev_fleet import runtime

    assert runtime.git_hook_disable_args is backend_sdk.git_hook_disable_args
    assert runtime.git_hook_disable_args_async is backend_sdk.git_hook_disable_args_async
    assert runtime.INSTALL_SANDBOX_MODE == backend_sdk.INSTALL_SANDBOX_MODE
    for private in ("config_hook_disable_args", "config_hook_disable_args_sandboxed_async"):
        assert not hasattr(runtime, private), private
