"""Sandboxed commands cannot reach the user service manager or the session buses.

A same-uid process connected to the user manager's socket or to a session bus can ask
a host process to start a program, and that program runs outside the sandbox. The
namespace plan therefore masks the manager's ``systemd`` directory and the
accessibility bus directory as directories, and the session bus socket (plus every
``unix:path=`` socket a bus address names) as a file, on every tier; the launcher sets
both bus address variables to ``disabled:``. These tests drive the host reader, the
pure plan, the launcher's socket stage (in-process, with :class:`CoveringLibc`) and the
environment scrub. ``test_sandbox_session_bus_real_sandbox.py`` proves the same under a
real kernel.
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import sandbox_argv, sandbox_plan
from kiro_crew.sandbox_plan import BACKEND_NAMESPACE, BACKEND_SEATBELT, PlanHost, SandboxRequest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace sandbox is Linux-only"
)

#: The real reader; the suite's guard replaces the module attribute for every test.
_REAL_ENDPOINTS = sandbox_argv._session_service_endpoints


_LISTENERS: list[socket.socket] = []


def _listen(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen(4)
    _LISTENERS.append(sock)


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A short empty directory (socket paths are capped near 108 bytes), removed after."""
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX, dir=short_tmp_base()) as d:
        yield Path(d)


@pytest.fixture
def runtime() -> Iterator[Path]:
    """A short runtime dir with live listeners."""
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX, dir=short_tmp_base()) as d:
        root = Path(d)
        for name in ("bus", "systemd/private", "at-spi/bus_0", "wayland-0", "other/named.sock"):
            _listen(root / name)
        try:
            yield root
        finally:
            while _LISTENERS:
                _LISTENERS.pop().close()


# The host reader.


def test_the_manager_and_accessibility_dirs_and_the_bus_sockets_are_listed(runtime: Path) -> None:
    dirs, sockets = _REAL_ENDPOINTS(
        -1,
        {
            "XDG_RUNTIME_DIR": str(runtime),
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/other/named.sock;unix:abstract=x",
            "AT_SPI_BUS_ADDRESS": f"unix:path={runtime}/at-spi/bus_0",
        },
    )
    assert dirs == (str(runtime / "systemd"), str(runtime / "at-spi"))
    # The address's socket and the derived ``bus``; the accessibility socket is left to
    # its directory's mask, and the abstract entry has no name to mask.
    assert sockets == (str(runtime / "bus"), str(runtime / "other" / "named.sock"))
    assert str(runtime / "wayland-0") not in sockets


def test_a_service_dir_not_made_yet_is_made_so_it_is_masked(monkeypatch, short_dir: Path) -> None:
    """The accessibility bus starts on demand; its directory, made now, is masked whole."""
    monkeypatch.setattr(sandbox_plan, "user_runtime_root", lambda uid: str(short_dir))
    dirs, _sockets = _REAL_ENDPOINTS(os.getuid(), {})
    # ``dbus-1`` holds ``services/``, which the session bus loads activatable services from.
    for leaf in ("systemd", "at-spi", "dbus-1"):
        made = short_dir / leaf
        assert made.is_dir() and (made.stat().st_mode & 0o777) == 0o700
        assert str(made) in dirs


def test_nothing_is_made_in_a_runtime_dir_another_uid_owns(monkeypatch, short_dir: Path) -> None:
    monkeypatch.setattr(sandbox_plan, "user_runtime_root", lambda uid: str(short_dir))
    _REAL_ENDPOINTS(os.getuid() + 1, {})
    assert list(short_dir.iterdir()) == []


def test_a_percent_encoded_address_names_the_socket_it_encodes(runtime: Path) -> None:
    _listen(runtime / "sp ace" / "b,us")
    encoded = f"unix:path={runtime}/sp%20ace/b%2Cus"
    _dirs, sockets = _REAL_ENDPOINTS(-1, {"DBUS_SESSION_BUS_ADDRESS": encoded})
    assert str(runtime / "sp ace" / "b,us") in sockets


def test_a_linked_runtime_dir_is_listed_under_both_spellings(
    runtime: Path, short_dir: Path
) -> None:
    link = short_dir / "rt"
    link.symlink_to(runtime)
    dirs, sockets = _REAL_ENDPOINTS(-1, {"XDG_RUNTIME_DIR": str(link)})
    assert str(link / "systemd") in dirs and str(runtime / "systemd") in dirs
    assert str(link / "bus") in sockets and str(runtime / "bus") in sockets


@pytest.mark.parametrize(
    "address",
    ["", "disabled:", "tcp:host=localhost,port=1", "unix:abstract=only", "garbage", "unix:path="],
)
def test_an_address_with_no_socket_name_adds_nothing(runtime: Path, address: str) -> None:
    _dirs, sockets = _REAL_ENDPOINTS(-1, {"DBUS_SESSION_BUS_ADDRESS": address})
    assert sockets == ()


def test_a_regular_file_or_a_missing_name_is_not_a_socket_to_mask(runtime: Path) -> None:
    (runtime / "plain").write_text("", encoding="utf-8")
    _dirs, sockets = _REAL_ENDPOINTS(
        -1, {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/plain;unix:path={runtime}/gone"}
    )
    assert sockets == ()


def test_the_seatbelt_backend_reads_no_session_endpoints(monkeypatch, tmp_path) -> None:
    calls: list[int] = []
    monkeypatch.setattr(
        sandbox_argv, "_session_service_endpoints", lambda uid, env: calls.append(uid) or ((), ())
    )
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    host = sandbox_argv._live_plan_host(request)
    assert calls == []
    assert host.session_service_dirs == () and host.session_bus_sockets == ()


def test_the_namespace_backend_reads_them_for_this_uid(monkeypatch) -> None:
    calls: list[int] = []

    def endpoints(uid, env):  # noqa: ANN001, ANN202
        calls.append(uid)
        return (("/run/user/7/systemd",), ("/run/user/7/bus",))

    monkeypatch.setattr(sandbox_argv, "_session_service_endpoints", endpoints)
    host = sandbox_argv._live_plan_host(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE))
    assert calls == [os.getuid()]
    assert host.session_service_dirs == ("/run/user/7/systemd",)
    assert host.session_bus_sockets == ("/run/user/7/bus",)


def test_the_gateway_pod_cli_spawn_keeps_the_session_services(monkeypatch) -> None:
    """Dev Fleet starts and stops pods as user units through ``kirocrew pod``."""
    calls: list[int] = []

    def endpoints(uid, env):  # noqa: ANN001, ANN202
        calls.append(uid)
        return (("/run/user/7/systemd",), ("/run/user/7/bus",))

    monkeypatch.setattr(sandbox_argv, "_session_service_endpoints", endpoints)
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    with sandbox_argv.session_services_kept(True):
        kept = sandbox_argv._live_plan_host(request)
    assert calls == []
    assert kept.session_services_kept and kept.session_service_dirs == ()
    payload = sandbox_plan.namespace_payload(sandbox_plan.plan_confinement(request, kept))
    assert payload["keep_session_bus"] == 1 and "bus_sockets" not in payload
    # Outside the block every spawn masks them again.
    again = sandbox_argv._live_plan_host(request)
    assert calls == [os.getuid()] and not again.session_services_kept


def _kept_during_wrap(monkeypatch, argv: list[str], **kwargs: object) -> bool:
    """What the plan would read for *argv* wrapped through the spawn chokepoint."""
    from kiro_crew import sandbox, sandbox_spawn

    seen: list[bool] = []

    def wrap(cmd, **_kw):  # noqa: ANN001, ANN202
        seen.append(sandbox_argv._SESSION_SERVICES_KEPT.get())
        return list(cmd), None

    # Through the facade, which reaches every member of the family that binds it.
    monkeypatch.setattr(sandbox, "wrap_argv", wrap)
    sandbox_spawn.sandboxed_spawn_argv(argv, "standard", env={}, **kwargs)
    assert sandbox_argv._SESSION_SERVICES_KEPT.get() is False
    return seen == [True]


POD_UP = [sys.executable, "-s", "-P", "-m", "kiro_crew", "pod", "up", "wt", "--json"]


def test_only_a_caller_that_names_it_keeps_the_session_services(monkeypatch) -> None:
    assert _kept_during_wrap(monkeypatch, POD_UP, keep_session_services=True)
    assert not _kept_during_wrap(monkeypatch, POD_UP)


@pytest.mark.parametrize(
    "argv",
    [
        POD_UP,
        [sys.executable, "-cimport os", "-m", "kiro_crew", "pod", "status", "x", "--json"],
        [sys.executable, "-P", "-m", "kiro_crew", "pod", "ls", "--json"],
    ],
)
def test_no_argv_shape_keeps_them_by_itself(monkeypatch, argv: list[str]) -> None:
    """A pod-CLI-looking argv, a glued ``-c`` one included, plans with the masks on."""
    assert not _kept_during_wrap(monkeypatch, argv)


def test_the_flag_must_be_a_bool(monkeypatch) -> None:
    from kiro_crew import sandbox_spawn

    with pytest.raises(TypeError):
        sandbox_spawn.sandboxed_spawn_argv(POD_UP, "standard", env={}, keep_session_services=1)


@pytest.mark.asyncio
async def test_the_async_form_threads_the_flag(monkeypatch) -> None:
    from kiro_crew import sandbox_spawn

    seen: list[object] = []

    def prepare(argv, **kw):  # noqa: ANN001, ANN202
        seen.append(kw.get("keep_session_services"))
        return list(argv), {}, None

    await sandbox_spawn.sandboxed_spawn_argv_async(
        POD_UP, "standard", keep_session_services=True, _prepare=prepare
    )
    await sandbox_spawn.sandboxed_spawn_argv_async(POD_UP, "standard", _prepare=prepare)
    assert seen == [True, None]


def test_dev_fleet_keeps_them_for_pod_unit_verbs_only() -> None:
    """The wheel copy's pod calls name the flag; provisioning and everything else do not."""
    import ast
    from pathlib import Path

    from kiro_crew.apps.builtins.dev_fleet import pod_cli, worktree_ops_pods

    # Each of the two spawns that name the flag asks ``pod_cli`` whether its verb keeps it.
    for module in (pod_cli, worktree_ops_pods):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        keeps = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.keyword) and node.arg == "keep_session_services"
        ]
        assert len(keeps) == 1, module.__name__
        assert isinstance(keeps[0], ast.Call), module.__name__
        assert ast.unparse(keeps[0].func).endswith("keeps_session_services"), module.__name__
    for args in (
        ["up", "kc-wt-x", "--json"],
        ["restart", "kc-wt-x", "--json"],
        ["down", "kc-wt-x", "--json"],
        ["status", "kc-wt-x", "--json"],
        ["ls", "--json"],
    ):
        assert pod_cli.keeps_session_services(args), args
    assert not pod_cli.keeps_session_services(["provision", "kc-wt-x"])
    assert not pod_cli.keeps_session_services(["up", "kc-wt-x", "--json", "--provision"])
    assert not pod_cli.keeps_session_services([])
    source = Path(worktree_ops_pods.__file__).read_text(encoding="utf-8")
    provision = source[source.index('["pod", "provision", name]') - 400 :][:900]
    assert "keep_session_services" not in provision


# The plan.


def _host(**fields: object) -> PlanHost:
    return PlanHost(home="/srv/u", uid=7, gid=7, **fields)  # type: ignore[arg-type]


@pytest.mark.parametrize("tier", ["standard", "strict", "cc"])
def test_every_tier_masks_the_manager_dir_and_the_bus_socket(tier: str) -> None:
    plan = sandbox_plan.plan_confinement(
        SandboxRequest(tier=tier),
        _host(
            session_service_dirs=("/run/user/7/systemd",),
            session_bus_sockets=("/run/user/7/bus",),
        ),
    )
    assert "/run/user/7/systemd" in plan.sensitive_dirs
    payload = sandbox_plan.namespace_payload(plan)
    assert payload["bus_sockets"] == ["/run/user/7/bus"]
    assert "/run/user/7/systemd" in payload["sensitive_dirs"]


def test_a_host_with_no_bus_renders_the_payload_it_rendered_before() -> None:
    plan = sandbox_plan.plan_confinement(SandboxRequest(tier="standard"), _host())
    assert "bus_sockets" not in sandbox_plan.namespace_payload(plan)


def test_a_caller_cannot_lift_the_manager_dir_with_a_visible_dir() -> None:
    """``extra_visible_dirs`` lifts what it names; no caller names the runtime dir."""
    plan = sandbox_plan.plan_confinement(
        SandboxRequest(tier="standard", extra_visible_dirs=("/srv/u/.config/gh",)),
        _host(session_service_dirs=("/run/user/7/systemd",)),
    )
    assert "/run/user/7/systemd" in plan.sensitive_dirs


# The launcher stage and the scrub, in-process.
#
# These launches keep their stand-ins and moved-aside sockets in ``short_dir``, not
# ``tmp_path``: CoveringLibc masks a socket by renaming it aside and renaming a stand-in
# onto its name, and rename(2) cannot cross filesystems. ``runtime`` lives under
# ``short_tmp_base()`` to fit the AF_UNIX path limit, while ``tmp_path`` follows
# ``--basetemp``, which can be on another filesystem (a tmpfs ``/tmp`` beside a
# ``/var/tmp`` run root).


def test_the_stand_ins_and_the_moved_aside_sockets_share_the_runtime_dirs_filesystem(
    runtime: Path, short_dir: Path
) -> None:
    from test_sandbox_launcher_program import CoveringLibc, launch, payload

    libc = CoveringLibc()
    run = launch(short_dir, payload(bus_sockets=[str(runtime / "bus")]), libc=libc)
    assert run.tmpfs_src is not None and libc.aside_root is not None
    runtime_device = os.stat(runtime).st_dev
    assert os.stat(run.tmpfs_src).st_dev == runtime_device
    assert os.stat(libc.aside_root).st_dev == runtime_device


def test_the_launcher_masks_each_bus_socket_so_a_connect_is_refused(
    runtime: Path, short_dir: Path
) -> None:
    from test_sandbox_launcher_program import launch, payload

    bus = runtime / "bus"
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    assert probe.connect_ex(str(bus)) == 0  # reachable before the mask
    probe.close()
    run = launch(short_dir, payload(bus_sockets=[str(bus), str(runtime / "absent")]))
    sandbox_launcher_program().mask_sensitive_files(run)
    assert bus.is_file() and not bus.is_socket()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as late:
        assert late.connect_ex(str(bus)) != 0
    # A sibling socket in the same runtime dir is untouched.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sibling:
        assert sibling.connect_ex(str(runtime / "wayland-0")) == 0


def test_the_bus_sockets_are_masked_before_dumpability_comes_back(
    runtime: Path, short_dir: Path
) -> None:
    from test_sandbox_launcher_program import launch, payload

    run = launch(short_dir, payload(bus_sockets=[str(runtime / "bus")]))
    run.nondumpable = True
    order: list[str] = []
    real_mount = run.libc.mount

    def mount(source, target, fstype, flags, data):  # noqa: ANN001, ANN202
        order.append("mount")
        return real_mount(source, target, fstype, flags, data)

    run.libc.mount = mount
    run.libc.prctl = lambda *args: order.append("prctl") or 0
    sandbox_launcher_program().mask_sensitive_files(run)
    assert order == ["mount", "prctl"]


@pytest.mark.parametrize("given", [None, "unix:path=/run/user/7/bus", "unix:abstract=/tmp/dbus-x"])
def test_the_child_is_handed_a_disabled_bus_address_whatever_it_had(
    tmp_path: Path, given: str | None
) -> None:
    from test_sandbox_launcher_program import launch, payload

    environ = (
        {} if given is None else {"DBUS_SESSION_BUS_ADDRESS": given, "AT_SPI_BUS_ADDRESS": given}
    )
    run = launch(tmp_path, payload(), environ=environ)
    sandbox_launcher_program().scrub_env(run)
    assert run.environ["DBUS_SESSION_BUS_ADDRESS"] == "disabled:"
    assert run.environ["AT_SPI_BUS_ADDRESS"] == "disabled:"


def test_the_pod_cli_spawn_keeps_the_bus_address_it_was_handed(tmp_path: Path) -> None:
    from test_sandbox_launcher_program import launch, payload

    address = "unix:path=/run/user/7/bus"
    run = launch(
        tmp_path, payload(keep_session_bus=1), environ={"DBUS_SESSION_BUS_ADDRESS": address}
    )
    sandbox_launcher_program().scrub_env(run)
    assert run.environ["DBUS_SESSION_BUS_ADDRESS"] == address


def sandbox_launcher_program():  # noqa: ANN201
    from kiro_crew import sandbox_launcher_program as program

    return program
