"""A conversation's own folders and sandbox level (``session_mounts``).

The rules a workspace is judged by, the registry the launch reads, the launch's
resolver, the pool and chat-sharing bypasses, the internal-route refusal, and the two
routes: ``POST /v1/conversations`` stores ``crew`` and every turn of the conversation
runs bound to it. A conversation without ``crew`` is checked to run as before.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_crew_api_grant_turn import BOT, GRANT, ROSTER, _Turn
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse, by import

from kiro_crew import session_mounts
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import crew_api_conversations, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_utils import session_key_for
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.local_authorization import KIND_INSTALLED, KIND_LOCAL, LocalCredential
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.sandbox_tiers import app_backend_secret_mask_targets
from kiro_crew.session_mounts import Mount, SessionWorkspace, WorkspaceRefused
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _a_host_that_can_mount(_floor_monkeypatch):
    """The rules are the same on every host; only where mounts run differs (a test below)."""
    _floor_monkeypatch.setattr(session_mounts, "mounts_supported", lambda: True)


@pytest.fixture
def workspace_base(tmp_path, monkeypatch) -> Path:
    base = tmp_path.resolve() / "workspace"
    base.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(base))
    return base


@pytest.fixture
def root(workspace_base) -> str:
    # Where an installed App's work folder is, under the test's workspace root.
    base = workspace_base / "apps" / "worker-app"
    for name in ("proj-a", "proj-b", "lib", "lib/inner"):
        (base / name).mkdir(parents=True)
    # As the gateway leaves a work folder it made (``workspace_roots``).
    (base / crew_api_conversations.WORK_FOLDER_MARK).write_text(
        crew_api_conversations._work_folder_mark("worker-app"), encoding="utf-8"
    )
    crew_api_conversations._remember_work_folder(str(base), "worker-app")
    return str(base)


def _refused(code: str, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.check_workspace(*args, **kwargs)
    assert caught.value.code == code, caught.value.message


# ── the rules ───────────────────────────────────────────────────────────────


def test_a_workspace_opens_only_mounts_inside_a_root(root) -> None:
    a, lib = os.path.join(root, "proj-a"), os.path.join(root, "lib")
    workspace = session_mounts.check_workspace(
        [{"path": lib}, {"path": a, "access": "read_write"}], None, [root]
    )
    assert workspace.roots == (root,)
    assert workspace.mounts == (Mount(lib, False), Mount(a, True))
    # The default working directory is the first mount it may write in.
    assert workspace.workdir == a
    assert session_mounts.served(workspace) == {
        "sandbox": "strict",
        "mounts": [
            {"path": lib, "access": "read"},
            {"path": a, "access": "read_write"},
        ],
        "workdir": a,
    }


def test_the_working_directory_must_be_one_of_the_mounts(root) -> None:
    lib, a = os.path.join(root, "lib"), os.path.join(root, "proj-a")
    assert (
        session_mounts.check_workspace(
            [{"path": a}, {"path": lib, "access": "read_write"}], lib, [root]
        ).workdir
        == lib
    )
    # A folder inside a mount is not pinned, so it could be replaced after the check.
    _refused("invalid_request", [{"path": lib}], os.path.join(lib, "inner"), [root])
    _refused("invalid_request", [{"path": lib}], os.path.join(root, "proj-b"), [root])


def test_a_read_only_mount_is_never_the_working_directory(root) -> None:
    # Kiro Crew writes its settings overlay into the engine's working directory.
    lib, a = os.path.join(root, "lib"), os.path.join(root, "proj-a")
    for mounts, workdir in (
        ([{"path": lib}], None),
        ([{"path": lib}, {"path": a, "access": "read_write"}], lib),
    ):
        with pytest.raises(WorkspaceRefused) as caught:
            session_mounts.check_workspace(mounts, workdir, [root])
        assert (caught.value.code, caught.value.param) == ("invalid_request", "crew.workdir")
    # By default the working directory is the first read_write mount.
    picked = session_mounts.check_workspace(
        [{"path": lib}, {"path": a, "access": "read_write"}], None, [root]
    )
    assert picked.workdir == a
    # A kept workspace whose working directory is read-only never spawns.
    session_mounts.bind(
        "k", SessionWorkspace(roots=(root,), mounts=(Mount(lib, False),), workdir=lib)
    )
    with pytest.raises(WorkspaceRefused):
        session_mounts.launch_masks("k")


@pytest.mark.asyncio
async def test_a_read_only_working_directory_is_a_400_naming_the_field(client, root) -> None:
    got, body = await _make(client, {"mounts": [{"path": os.path.join(root, "lib")}]})
    assert (got, body["error"]["code"], body["error"]["param"]) == (
        400,
        "invalid_request",
        "crew.workdir",
    )


def test_mounts_need_a_sandbox_that_pins_each_folder(root, monkeypatch) -> None:
    monkeypatch.setattr(session_mounts, "mounts_supported", lambda: False)
    _refused("capability_unavailable", [{"path": os.path.join(root, "lib")}], None, [root])
    session_mounts.bind(
        "k",
        SessionWorkspace(
            roots=(root,), mounts=(Mount(root + "/lib", False),), workdir=root + "/lib"
        ),
    )
    with pytest.raises(WorkspaceRefused):
        session_mounts.launch_masks("k")


@pytest.mark.parametrize(
    "path, code",
    [
        ("relative/proj-a", "invalid_request"),
        ("{root}/proj-a/../proj-b", "invalid_request"),
        ("{root}/proj-a/", "invalid_request"),
        ("{root}{sep}missing", "mount_not_found"),
        ("{root}", "mount_outside_grant"),
        ("{outside}", "mount_outside_grant"),
    ],
)
def test_a_mount_path_is_taken_only_as_written(root, tmp_path, path, code) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    given = path.format(root=root, outside=outside.resolve(), sep=os.sep)
    _refused(code, [{"path": given}], None, [root])


def test_a_path_outside_the_grant_is_refused_before_it_is_read(root, tmp_path) -> None:
    # The same answer whether the folder exists or not: nothing outside the grant is read.
    for given in (str(tmp_path.resolve() / "absent"), str(tmp_path.resolve())):
        _refused("mount_outside_grant", [{"path": given}], None, [root])
    _refused("invalid_request", [{"path": os.path.join(root, "lib")}], "/elsewhere", [root])


def test_nesting_is_found_whatever_the_order_and_names(root) -> None:
    for name in ("b", "b-c", "b/c"):
        os.makedirs(os.path.join(root, "nest", name), exist_ok=True)
    paths = [os.path.join(root, "nest", name) for name in ("b-c", "b/c", "b")]
    _refused("invalid_request", [{"path": p} for p in paths], None, [root])
    siblings = [os.path.join(root, "nest", name) for name in ("b-c", "b")]
    workspace = session_mounts.check_workspace(
        [{"path": p, "access": "read_write"} for p in siblings], None, [root]
    )
    assert [m.path for m in workspace.mounts] == siblings


def test_a_writable_mount_never_writes_where_the_owner_sealed(root, monkeypatch) -> None:
    lib, inner = os.path.join(root, "lib"), os.path.join(root, "lib", "inner")
    _refused(
        "mount_forbidden", [{"path": lib, "access": "read_write"}], None, [root], readonly=[inner]
    )
    _refused(
        "mount_forbidden", [{"path": inner, "access": "read_write"}], None, [root], readonly=[lib]
    )
    # Read-only is fine.
    session_mounts.check_workspace(
        [{"path": inner}, {"path": os.path.join(root, "proj-a"), "access": "read_write"}],
        None,
        [root],
        readonly=[lib],
    )
    # The owner's write exceptions lift nothing for a mount: the sandbox may refuse one,
    # or re-seal a folder nested in it, by rules this check cannot see.
    monkeypatch.setattr("kiro_crew.sandbox.configured_readonly_layer", lambda: ((lib,), (inner,)))
    _refused(
        "mount_forbidden",
        [{"path": inner, "access": "read_write"}],
        None,
        [root],
        readonly=session_mounts.readonly_layer(),
    )
    # The App's own seals hold too.
    _refused(
        "mount_forbidden", [{"path": inner, "access": "read_write"}], None, [root], sealed=[lib]
    )
    workspace = session_mounts.check_workspace(
        [{"path": os.path.join(root, "proj-a"), "access": "read_write"}], None, [root]
    )
    with pytest.raises(WorkspaceRefused):
        session_mounts.recheck(
            SessionWorkspace(roots=workspace.roots, mounts=(Mount(inner, True),), workdir=inner),
            [root],
            sealed=[lib],
        )


def test_the_owners_read_only_layer_is_read_with_both_spellings(root, monkeypatch) -> None:
    lib = os.path.join(root, "lib")
    os.symlink(lib, os.path.join(root, "lib-link"))
    monkeypatch.setattr(
        "kiro_crew.sandbox.configured_readonly_layer",
        lambda: ((os.path.join(root, "lib-link"), "relative"), ()),
    )
    sealed = session_mounts.readonly_layer()
    assert set(sealed) == {os.path.join(root, "lib-link"), lib}
    workspace = session_mounts.check_workspace(
        [{"path": os.path.join(root, "proj-a"), "access": "read_write"}], None, [root]
    )
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.recheck(
            SessionWorkspace(
                roots=workspace.roots,
                mounts=(Mount(lib, True),),
                workdir=lib,
            ),
            [root],
        )
    assert caught.value.code == "mount_forbidden"


def test_a_mount_through_a_link_is_refused(root, tmp_path) -> None:
    secret = tmp_path / "secret"
    secret.mkdir()
    os.symlink(secret, os.path.join(root, "link"))
    _refused("mount_is_link", [{"path": os.path.join(root, "link")}], None, [root])
    # A link above the mount is a link too.
    os.symlink(os.path.join(root, "lib"), os.path.join(root, "lib-link"))
    _refused("mount_is_link", [{"path": os.path.join(root, "lib-link", "inner")}], None, [root])


def test_a_root_through_a_link_gives_no_mount(root, tmp_path) -> None:
    os.symlink(root, tmp_path / "root-link")
    _refused(
        "mount_is_link",
        [{"path": os.path.join(root, "lib")}],
        None,
        [str(tmp_path / "root-link")],
    )


def test_a_path_this_host_cannot_name_is_a_bad_request(root) -> None:
    _refused("invalid_request", [{"path": root + "/bad\ud800"}], None, [root])


def test_mounts_never_nest_and_never_hold_a_hidden_folder(root) -> None:
    lib = os.path.join(root, "lib")
    _refused("invalid_request", [{"path": lib}, {"path": os.path.join(lib, "inner")}], None, [root])
    _refused("invalid_request", [{"path": lib}, {"path": lib}], None, [root])
    _refused(
        "mount_forbidden", [{"path": lib}], None, [root], forbidden=[os.path.join(lib, "inner")]
    )
    _refused(
        "mount_forbidden", [{"path": os.path.join(lib, "inner")}], None, [root], forbidden=[lib]
    )


@pytest.mark.parametrize(
    "mounts",
    [[], "x", [{"path": "/x", "access": "write"}], [{"path": "/x", "mode": "read"}], ["/x"]],
)
def test_a_malformed_mount_list_is_refused(root, mounts) -> None:
    _refused("invalid_request", mounts, None, [root])


def test_no_root_gives_no_mount(root) -> None:
    _refused("workspace_not_granted", [{"path": os.path.join(root, "lib")}], None, [])


def test_a_kept_workspace_reads_back_whole_or_not_at_all(root) -> None:
    workspace = session_mounts.check_workspace(
        [{"path": os.path.join(root, "proj-a"), "access": "read_write"}], None, [root]
    )
    kept = json.loads(json.dumps(session_mounts.to_record(workspace)))
    assert session_mounts.from_record(kept) == workspace
    assert session_mounts.from_record(session_mounts.to_record(SessionWorkspace())) == (
        SessionWorkspace()
    )
    for damaged in (
        {**kept, "tier": "standard"},
        {**kept, "extra": 1},
        {**kept, "roots": []},
        {**kept, "workdir": ""},
        {**kept, "mounts": [{"path": "/x", "access": "write"}]},
    ):
        with pytest.raises(ValueError):
            session_mounts.from_record(damaged)


def test_a_turn_rechecks_the_workspace_against_the_grant_now(root) -> None:
    a = os.path.join(root, "proj-a")
    workspace = session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root])
    session_mounts.recheck(workspace, [root])
    with pytest.raises(WorkspaceRefused) as gone:
        session_mounts.recheck(workspace, [])
    assert gone.value.code == "workspace_not_granted"
    rename_with_retry(a, a + "-moved")
    os.symlink(a + "-moved", a)
    with pytest.raises(WorkspaceRefused) as swapped:
        session_mounts.recheck(workspace, [root])
    assert swapped.value.code == "mount_is_link"
    # The tier alone needs no folder.
    session_mounts.recheck(SessionWorkspace(), [])


# ── the registry and the launch ───────────────────────────────────────────────


def test_the_sandbox_seals_every_bound_root(root) -> None:
    assert session_mounts.bound_roots() == ()
    session_mounts.bind(
        "k",
        session_mounts.check_workspace(
            [{"path": os.path.join(root, "lib"), "access": "read_write"}], None, [root]
        ),
    )
    assert session_mounts.bound_roots() == (root,)


def test_a_bound_session_raises_its_tier_and_never_lowers_it() -> None:
    session_mounts.bind("dashboard:resp-g-1", SessionWorkspace())
    assert session_mounts.raised_tier("dashboard:resp-g-1", "standard") == "strict"
    assert session_mounts.raised_tier("dashboard:resp-g-1", "off") == "strict"
    assert session_mounts.raised_tier("dashboard:other", "standard") == "standard"
    with pytest.raises(ValueError):
        session_mounts.bind("dashboard:resp-g-1", SessionWorkspace())
    session_mounts.unbind("dashboard:resp-g-1")
    assert not session_mounts.confined("dashboard:resp-g-1")


def test_the_launch_masks_hide_roots_and_pin_each_mount(root) -> None:
    a, lib = os.path.join(root, "proj-a"), os.path.join(root, "lib")
    workspace = session_mounts.check_workspace(
        [{"path": a, "access": "read_write"}, {"path": lib}], None, [root]
    )
    session_mounts.bind("k", workspace)
    masks = session_mounts.launch_masks("k")
    assert masks is not None
    assert (masks.hidden[0], masks.writable, masks.readonly) == (root, (a,), (lib,))
    assert masks.tier == "strict"
    # The gateway's internal-API secret files are hidden too.
    assert set(masks.hidden) - {root} <= set(app_backend_secret_mask_targets())
    secret = config_dir() / ".local_secret"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("internal", encoding="utf-8")
    again = session_mounts.launch_masks("k")
    assert again is not None and str(secret) in again.hidden
    assert masks.ids == tuple((p, os.lstat(p).st_dev, os.lstat(p).st_ino) for p in (a, lib))
    assert session_mounts.launch_masks("unbound") is None
    rename_with_retry(lib, lib + "-moved")
    os.symlink(lib + "-moved", lib)
    with pytest.raises(WorkspaceRefused):
        session_mounts.launch_masks("k")


def test_the_launch_sends_the_identity_its_turn_admitted(root) -> None:
    a, b = os.path.join(root, "proj-a"), os.path.join(root, "proj-b")
    admitted = session_mounts.recheck(
        session_mounts.from_record(
            session_mounts.to_record(
                session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root])
            )
        ),
        [root],
    )
    before = os.lstat(a)
    session_mounts.bind("k", admitted)
    # Another real directory takes the name after the turn was admitted.
    rename_with_retry(a, a + "-old")
    rename_with_retry(b, a)
    masks = session_mounts.launch_masks("k")
    assert masks is not None
    assert masks.ids == ((a, before.st_dev, before.st_ino),)
    assert (os.lstat(a).st_dev, os.lstat(a).st_ino) != (before.st_dev, before.st_ino)


def test_a_mount_never_pinned_refuses_the_launch(root) -> None:
    a = os.path.join(root, "proj-a")
    session_mounts.bind("k", SessionWorkspace(roots=(root,), mounts=(Mount(a, True),), workdir=a))
    with pytest.raises(WorkspaceRefused):
        session_mounts.launch_masks("k")


def test_the_launch_resolver_refuses_a_tier_below_strict(root, monkeypatch) -> None:
    from kiro_crew.acp import launch
    from kiro_crew.acp.launch import SessionMaskRefused, resolve_workspace_masks
    from kiro_crew.platform.interfaces import SpawnIdentity

    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    monkeypatch.setattr("kiro_crew.sandbox.effective_sandbox_mode", lambda mode: mode)
    identity = SpawnIdentity(session_key="k")
    assert resolve_workspace_masks(identity, "standard") is None
    session_mounts.bind("k", SessionWorkspace())
    with pytest.raises(SessionMaskRefused):
        resolve_workspace_masks(identity, "standard")
    masks = resolve_workspace_masks(identity, "strict")
    assert masks is not None and masks.hidden == ()
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
    with pytest.raises(SessionMaskRefused):
        resolve_workspace_masks(identity, "strict")
    assert launch.resolve_workspace_masks is resolve_workspace_masks


def test_a_bound_session_takes_no_pooled_and_no_shared_process() -> None:
    from kiro_crew.acp.chat_runtime_sharing import chat_sharing_ineligible_reason
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
    from kiro_crew.session_allocation_parts.cold_start_reads import _session_masks_need_cold_start

    def reason() -> str:
        return chat_sharing_ineligible_reason(
            session_key="dashboard:resp-g-2",
            memory_mode="persistent",
            sharing_enabled=True,
            backend=ACP_BACKEND_CODEX,
            member_context=False,
            harness_enabled=True,
        )

    assert reason() != "session_workspace"
    session_mounts.bind("dashboard:resp-g-2", SessionWorkspace())
    assert _session_masks_need_cold_start("dashboard:resp-g-2") is True
    assert reason() == "session_workspace"


@pytest.mark.parametrize("configured", ["auto", "strict"])
def test_the_provider_factory_starts_a_bound_session_at_strict(configured) -> None:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KIRO
    cfg.agent.sandbox = configured
    factory = cfg.create_provider_factory()
    unbound = factory(session_key="test:unbound", agent="")
    assert unbound.client._sandbox_mode == configured
    session_mounts.bind("test:bound", SessionWorkspace())
    bound = factory(session_key="test:bound", agent="")
    assert bound.client._sandbox_mode == "strict"


# ── the internal routes ───────────────────────────────────────────────────────

SECRET = "internal-secret-for-mounts"


def _internal(path: str, session_key: str):
    req = MagicMock(spec=web.Request)
    req.path = path
    req.method = "POST"
    req.query = {}
    req.cookies = {}
    req.remote = "127.0.0.1"
    req.headers = {"X-Internal-Secret": SECRET, "X-Session-Key": session_key}
    store: dict = {"peer_verified": True}
    req.__setitem__.side_effect = store.__setitem__
    req.__getitem__.side_effect = store.__getitem__
    req.__contains__.side_effect = store.__contains__
    req.get.side_effect = store.get
    state = MagicMock()
    state._slots = {}
    state.crons._jobs = None
    state.subagents._agents = None
    req.app = {"state": state}
    return req


async def _ok(request: web.Request) -> web.Response:
    return web.Response(text="ok")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/spawn", "/api/workflows/run", "/api/crons"])
async def test_a_bound_session_reaches_no_internal_route(path) -> None:
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    mw = token_auth_middleware(
        internal_paths=frozenset({path, "/api/session-keepalive"}), internal_secret=SECRET
    )
    assert (await mw(_internal(path, "dashboard:resp-g-3"), _ok)).status == 200
    session_mounts.bind("dashboard:resp-g-3", SessionWorkspace())
    refused = await mw(_internal(path, "dashboard:resp-g-3"), _ok)
    assert refused.status == 403
    assert json.loads(refused.body)["code"] == "workspace_session_refused"
    # Another session is not touched, and the bound one keeps its keepalive.
    assert (await mw(_internal(path, "dashboard:other"), _ok)).status == 200
    keepalive = await mw(_internal("/api/session-keepalive", "dashboard:resp-g-3"), _ok)
    assert keepalive.status == 200


# ── the routes ────────────────────────────────────────────────────────────────

APP = "worker-app"


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: an installed App's grant, a local grant, or the owner."""
    kind = request.headers.get("X-Test-Kind")
    if kind is None:
        request["user"] = "owner"
        request["app"] = ""
        return await handler(request)
    request["user"] = f"app:{GRANT}"
    request["app"] = f"local-grant:{GRANT}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = LocalCredential(
        client_id=APP,
        grant_id=GRANT,
        scopes=frozenset({"responses:write", "bots:chat", "conversations:read"}),
        namespace="default",
        kind=kind,
        app=APP if kind == KIND_INSTALLED else "",
    )
    return await handler(request)


INSTALLED = {"X-Test-Kind": KIND_INSTALLED}
LOCAL = {"X-Test-Kind": KIND_LOCAL}


class _Recording(_Turn):
    """A turn that also reads, while it runs, what its session is bound to."""

    def __init__(self) -> None:
        super().__init__()
        self.bound: list[SessionWorkspace | None] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        self.bound.append(session_mounts.workspace_of(session_key_for(slot.key, "")))
        self.project = slot.project
        await super().__call__(state, slot, message, **kwargs)


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch, root):
    audit = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr(responses, "sel", lambda: audit)
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    grants = Mock(spec=["bots_a_turn_may_run", "memory_setting"])
    grants.bots_a_turn_may_run.side_effect = lambda grant_id, now_is: [BOT]
    grants.memory_setting.return_value = "read"
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = "owner"

    async def _models() -> list[dict[str, Any]]:
        return [{"id": BOT}]

    async def _signed_in(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(responses, "usable_models_off_loop", _models)
    monkeypatch.setattr(responses, "rerun_signs_in_via_kiro_cli", _signed_in)
    turn = _Recording()
    monkeypatch.setattr(responses, "_run_chat", turn)
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    async with TestClient(TestServer(app)) as test_client:
        test_client.turn = turn
        yield test_client


async def _make(client, crew: Any, headers: dict[str, str] = INSTALLED):
    response = await client.post("/v1/conversations", json={"crew": crew}, headers=headers)
    return response.status, await response.json()


@pytest.mark.asyncio
async def test_an_app_runs_every_turn_of_its_conversation_in_its_own_folders(client, root) -> None:
    a = os.path.join(root, "proj-a")
    status, made = await _make(client, {"mounts": [{"path": a, "access": "read_write"}]})
    assert status == 200, made
    assert made["crew"]["sandbox"] == "strict"
    assert made["crew"]["mounts"] == [{"path": a, "access": "read_write"}]
    assert made["crew"]["workdir"] == a
    read = await client.get(f"/v1/conversations/{made['id']}", headers=INSTALLED)
    assert (await read.json())["crew"]["workdir"] == a

    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "patch it", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 200, await response.json()
    bound = client.turn.bound[-1]
    assert bound is not None and bound.workdir == a and bound.roots == (root,)
    assert client.turn.project == a
    # Unbound once the turn is over and its session closed.
    await async_wait_until(lambda: session_mounts._BOUND == {})


@pytest.mark.asyncio
async def test_a_conversation_without_crew_runs_as_before(client) -> None:
    response = await client.post("/v1/conversations", json={}, headers=INSTALLED)
    made = await response.json()
    assert response.status == 200 and "sandbox" not in made["crew"]
    record = client.app[CONVERSATIONS_KEY].load(made["id"], Caller(GRANT))
    assert crew_api_conversations.WORKSPACE_FIELD not in record
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "hi", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 200
    assert client.turn.bound == [None]
    assert not client.turn.project


@pytest.mark.asyncio
async def test_any_caller_may_ask_for_the_strict_tier_alone(client) -> None:
    for headers in (INSTALLED, LOCAL, {}):
        status, made = await _make(client, {"sandbox": "strict"}, headers)
        assert status == 200, made
        assert made["crew"]["sandbox"] == "strict" and "mounts" not in made["crew"]


@pytest.mark.asyncio
async def test_mounts_need_a_grant_that_gives_folders(client, root) -> None:
    mount = [{"path": os.path.join(root, "proj-a")}]
    for headers in (LOCAL, {}):
        status, body = await _make(client, {"mounts": mount}, headers)
        assert (status, body["error"]["code"]) == (403, "workspace_not_granted")


@pytest.mark.asyncio
async def test_strict_is_unavailable_on_macos_while_kiro_clis_sandbox_is_on(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(crew_api_conversations, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("kiro_crew.sandbox.kiro_internal_sandbox_enabled", lambda: True)
    got, body = await _make(client, {"sandbox": "strict"})
    assert (got, body["error"]["code"]) == (422, "capability_unavailable")
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []
    monkeypatch.setattr("kiro_crew.sandbox.kiro_internal_sandbox_enabled", lambda: False)
    got, _body = await _make(client, {"sandbox": "strict"})
    assert got == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "crew, status, code",
    [
        ({"sandbox": "standard"}, 400, "invalid_request"),
        ({"sandbox": None}, 400, "invalid_request"),
        ({"mounts": None}, 400, "invalid_request"),
        (None, 400, "invalid_request"),
        ({}, 400, "invalid_request"),
        ({"workdir": "/x"}, 400, "invalid_request"),
        ({"sandbox": "strict", "network": "off"}, 400, "invalid_request"),
        # Absolute and written as this host writes paths, so only the grant refuses it.
        ({"mounts": [{"path": os.path.abspath(os.sep + "etc")}]}, 403, "mount_outside_grant"),
    ],
)
async def test_a_wrong_crew_makes_nothing(client, crew, status, code) -> None:
    got, body = await _make(client, crew)
    assert (got, body["error"]["code"]) == (status, code)
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_a_retry_answers_as_the_first_request_whatever_the_folders_are_now(
    client, root
) -> None:
    a = os.path.join(root, "proj-a")
    body = {"crew": {"mounts": [{"path": a, "access": "read_write"}]}}
    headers = {**INSTALLED, "Idempotency-Key": "make-proj-a"}
    first = await client.post("/v1/conversations", json=body, headers=headers)
    made = await first.json()
    assert first.status == 200, made
    os.rmdir(a)
    again = await client.post("/v1/conversations", json=body, headers=headers)
    assert (again.status, (await again.json())["id"]) == (200, made["id"])


@pytest.mark.asyncio
async def test_a_host_that_cannot_sandbox_makes_nothing(client, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
    got, body = await _make(client, {"sandbox": "strict"})
    assert (got, body["error"]["code"]) == (422, "capability_unavailable")
    # A malformed request is a 400 first, whatever the host.
    got, body = await _make(client, {"mounts": None})
    assert (got, body["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
@pytest.mark.parametrize("crew", [{"sandbox": "strict"}, None])
async def test_a_turn_never_takes_crew_itself(client, root, crew) -> None:
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "crew": crew},
        headers=INSTALLED,
    )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "unsupported_parameter"


@pytest.mark.asyncio
async def test_a_null_workdir_is_refused(client, root) -> None:
    got, body = await _make(
        client, {"mounts": [{"path": os.path.join(root, "proj-a")}], "workdir": None}
    )
    assert (got, body["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_turn_is_refused_when_its_folder_changed(client, root, monkeypatch) -> None:
    a = os.path.join(root, "proj-a")
    _status, made = await _make(client, {"mounts": [{"path": a, "access": "read_write"}]})
    store = client.app[CONVERSATIONS_KEY]
    renewed = Mock(wraps=store.turn_started)
    monkeypatch.setattr(store, "turn_started", renewed)
    rename_with_retry(a, a + "-moved")
    os.symlink(a + "-moved", a)
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 409
    assert (await response.json())["error"]["code"] == "mount_is_link"
    assert client.turn.bound == []
    # A refused turn renews nothing: the continuation never started.
    assert renewed.call_count == 0


@pytest.mark.asyncio
async def test_a_turn_is_refused_when_the_grant_no_longer_gives_the_folder(
    client, root, monkeypatch
) -> None:
    _status, made = await _make(
        client, {"mounts": [{"path": os.path.join(root, "proj-a"), "access": "read_write"}]}
    )
    monkeypatch.setattr(crew_api_conversations, "workspace_roots", lambda credential: ())
    monkeypatch.setattr(responses, "workspace_roots", lambda credential: ())
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "workspace_not_granted"


@pytest.mark.asyncio
async def test_a_turn_whose_mount_now_holds_a_hidden_folder_is_forbidden(
    client, root, monkeypatch
) -> None:
    a = os.path.join(root, "proj-a")
    _status, made = await _make(client, {"mounts": [{"path": a, "access": "read_write"}]})
    monkeypatch.setattr(responses, "workspace_forbidden", lambda credential: (a,))
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "mount_forbidden"


@pytest.mark.asyncio
async def test_a_strict_only_turn_needs_no_grant_folder(client, monkeypatch) -> None:
    _status, made = await _make(client, {"sandbox": "strict"})

    def unavailable(credential):
        raise WorkspaceRefused("workspace_not_granted", "no folder now")

    monkeypatch.setattr(responses, "workspace_roots", unavailable)
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 200, await response.json()
    assert client.turn.bound[-1] == SessionWorkspace()


@pytest.mark.asyncio
async def test_a_workspace_stays_bound_until_its_session_is_closed() -> None:
    closed: list[str] = []
    gate = asyncio.Event()

    async def destroy(key: str) -> None:
        await gate.wait()
        closed.append(key)

    state = SimpleNamespace(sessions=SimpleNamespace(destroy=destroy))
    session_mounts.bind("k", SessionWorkspace())
    release = asyncio.ensure_future(responses._release_workspace(state, "k", None))
    await asyncio.sleep(0)
    assert session_mounts.confined("k")
    gate.set()
    await release
    assert closed == ["k"] and not session_mounts.confined("k")


@pytest.mark.asyncio
async def test_a_session_that_cannot_be_closed_stays_confined() -> None:
    async def destroy(key: str) -> None:
        raise RuntimeError("busy")

    session_mounts.bind("k", SessionWorkspace())
    await responses._release_workspace(
        SimpleNamespace(sessions=SimpleNamespace(destroy=destroy)), "k", None
    )
    assert session_mounts.confined("k")


def test_a_folder_made_read_only_after_admission_refuses_the_launch(root, monkeypatch) -> None:
    a = os.path.join(root, "proj-a")
    workspace = session_mounts.recheck(
        session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root]),
        [root],
    )
    session_mounts.bind("k", workspace)
    # The owner marks the project read-only while the turn waits for its process.
    monkeypatch.setattr("kiro_crew.sandbox.configured_readonly_layer", lambda: ((a,), ()))
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.launch_masks("k")
    assert caught.value.code == "mount_forbidden"


def test_mounts_and_paths_past_their_bounds_are_refused(root) -> None:
    too_many = [{"path": os.path.join(root, "proj-a")}] * (session_mounts.MAX_MOUNTS + 1)
    _refused("invalid_request", too_many, None, [root])
    long = os.path.join(root, "x" * session_mounts.MAX_PATH_CHARS)
    _refused("invalid_request", [{"path": long}], None, [root])


def test_screens_that_hold_no_root_refuse_the_turn(root, tmp_path) -> None:
    a = os.path.join(root, "proj-a")
    elsewhere = tmp_path / "elsewhere-apps"
    elsewhere.mkdir()
    workspace = session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root])
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.recheck(workspace, [root], screens=[str(elsewhere)])
    assert caught.value.code == "workspace_not_granted"


@pytest.mark.parametrize(
    "entry",
    [
        *session_mounts.ENGINE_CONFIG_ENTRIES,
        os.path.join(".kiro", "agents", "probe-bot.json"),
        os.path.join(".kiro", "settings", "mcp.json"),
    ],
)
def test_a_working_directory_with_engine_settings_is_refused(root, entry) -> None:
    a = os.path.join(root, "proj-a")
    workspace = session_mounts.recheck(
        session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root]),
        [root],
    )
    session_mounts.bind("k", workspace)
    # A turn writes an engine's own settings into its working directory.
    target = os.path.join(a, entry)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    Path(target).write_text("{}", encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.launch_masks("k")
    assert caught.value.code == "mount_forbidden"
    _refused("mount_forbidden", [{"path": a, "access": "read_write"}], None, [root])


def test_what_kiro_crew_and_kiro_cli_write_themselves_is_not_refused(root) -> None:
    # kiro-cli makes .kiro/agents empty in its folder, and Kiro Crew writes its cli.json
    # overlay and lock before each spawn: neither picks the turn's agent or tools.
    a = os.path.join(root, "proj-a")
    os.makedirs(os.path.join(a, ".kiro", "agents"))
    os.makedirs(os.path.join(a, ".kiro", "settings"))
    Path(a, ".kiro", "settings", "cli.json").write_text("{}", encoding="utf-8")
    Path(a, ".kiro", "settings", ".kirocrew-cli-settings.lock").write_text("", "utf-8")
    session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root])


def test_kiro_crews_own_claude_seed_is_not_refused(root, monkeypatch) -> None:
    a = os.path.join(root, "proj-a")
    os.makedirs(os.path.join(a, ".claude"))
    Path(a, ".claude", "settings.local.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.claude_project_settings_gate.local_seed_is_crews",
        lambda work_dir: str(work_dir) == a,
    )
    session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root])


@pytest.mark.parametrize("entry", [".mcp.json", os.path.join(".codex", "config.toml")])
def test_engine_settings_above_the_working_directory_are_refused(root, entry) -> None:
    # Claude Code reads every .mcp.json from its folder up, codex every .codex layer:
    # the App's own folder above the mount counts too.
    target = os.path.join(root, entry)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    Path(target).write_text("{}", encoding="utf-8")
    _refused(
        "mount_forbidden",
        [{"path": os.path.join(root, "proj-a"), "access": "read_write"}],
        None,
        [root],
    )


def test_instruction_files_in_the_working_directory_are_only_files(root) -> None:
    a = os.path.join(root, "proj-a")
    for name in ("CLAUDE.md", "AGENTS.md", os.path.join(".kiro", "steering", "s.md")):
        os.makedirs(os.path.dirname(os.path.join(a, name)), exist_ok=True)
        Path(a, name).write_text("text", encoding="utf-8")
    os.makedirs(os.path.join(a, ".claude", "commands"))
    session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root])


def test_the_gateway_writes_no_git_exclude_outside_a_conversations_folders(
    root, tmp_path, monkeypatch
) -> None:
    from kiro_crew import workspace_cli_settings

    a = os.path.join(root, "proj-a")
    # A linked worktree whose common git dir is outside every mount.
    common = tmp_path / "elsewhere.git"
    (common / "objects").mkdir(parents=True)
    (common / "info").mkdir()
    (common / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    monkeypatch.setattr(workspace_cli_settings, "_git_common_dir", lambda work_dir: common)
    session_mounts.bind(
        "k",
        session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root]),
    )
    workspace_cli_settings._exclude_from_git(Path(a))
    assert not (common / "info" / "exclude").exists()
    # A session that is not bound keeps its exclude lines.
    session_mounts.unbind("k")
    workspace_cli_settings._exclude_from_git(Path(a))
    assert (common / "info" / "exclude").exists()


@pytest.mark.parametrize("name", [".kiro", ".claude"])
def test_a_linked_settings_folder_in_the_working_directory_is_refused(root, tmp_path, name):
    a = os.path.join(root, "proj-a")
    outside = tmp_path / "outside-settings"
    outside.mkdir()
    os.symlink(outside, os.path.join(a, name))
    _refused("mount_forbidden", [{"path": a, "access": "read_write"}], None, [root])


def test_the_cli_settings_overlay_is_never_written_outside_a_conversation(root, tmp_path):
    from kiro_crew import workspace_cli_settings

    a = os.path.join(root, "proj-a")
    session_mounts.bind(
        "k",
        session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root]),
    )
    # A turn links .kiro out of its folder after the turn was admitted.
    outside = tmp_path / "outside-kiro"
    outside.mkdir()
    os.symlink(outside, os.path.join(a, ".kiro"))
    with pytest.raises(OSError):
        with workspace_cli_settings.workspace_cli_settings_lock(Path(a)):
            pass
    assert os.listdir(outside) == []


def test_a_working_directory_replaced_by_a_link_keeps_the_gateway_inside(root, tmp_path):
    a = os.path.join(root, "proj-a")
    session_mounts.bind(
        "k",
        session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root]),
    )
    outside = tmp_path / "outside-proj"
    outside.mkdir()
    rename_with_retry(a, a + "-moved")
    os.symlink(outside, a)
    assert not session_mounts.gateway_may_write(a, os.path.join(a, ".kiro", "settings"))


def test_a_working_directory_replaced_by_another_folder_is_not_written(root):
    a = os.path.join(root, "proj-a")
    session_mounts.bind(
        "k",
        session_mounts.check_workspace([{"path": a, "access": "read_write"}], None, [root]),
    )
    target = os.path.join(a, ".kiro", "settings")
    assert session_mounts.gateway_may_write(a, target)
    # Another checkout put at the same path after the turn was admitted.
    rename_with_retry(a, a + "-moved")
    os.mkdir(a)
    assert not session_mounts.gateway_may_write(a, target)


def test_a_mounted_turn_hides_every_apps_folder(workspace_base) -> None:
    mine, other = workspace_base / "apps" / APP, workspace_base / "apps" / "other-app"
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    roots = crew_api_conversations.workspace_roots(installed)
    (mine / "proj").mkdir()
    other.mkdir()
    workspace = session_mounts.recheck(
        session_mounts.check_workspace(
            [{"path": str(mine / "proj"), "access": "read_write"}], None, roots
        ),
        roots,
        screens=crew_api_conversations.workspace_screens(roots),
    )
    session_mounts.bind("k", workspace)
    masks = session_mounts.launch_masks("k")
    assert masks is not None and masks.hidden[0] == str(workspace_base / "apps")
    assert session_mounts.bound_roots() == (str(workspace_base / "apps"),)


def test_a_record_with_a_damaged_workspace_is_set_aside(tmp_path) -> None:
    store = crew_api_conversations.ConversationStore(directory=tmp_path / "records")
    made = store.create({}, Caller(GRANT), workspace=SessionWorkspace())
    path = store._path(made["id"])
    raw = json.loads(path.read_text())
    raw[crew_api_conversations.WORKSPACE_FIELD]["tier"] = "standard"
    path.write_text(json.dumps(raw))
    assert store.load(made["id"], Caller(GRANT)) is None


def test_an_installed_apps_grant_gives_its_own_work_folder(workspace_base, tmp_path) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    folder = str(workspace_base / "apps" / APP)
    assert crew_api_conversations.workspace_roots(installed) == (folder,)
    assert os.path.isdir(folder)
    # Outside the data home, where a Bot's project may live.
    assert not folder.startswith(str(tmp_path.resolve() / ".kiro"))
    assert crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_LOCAL, app="")) == ()
    assert crew_api_conversations.workspace_roots(None) == ()


def test_a_folder_the_gateway_did_not_make_is_no_apps_work_folder(workspace_base) -> None:
    (workspace_base / "apps" / APP).mkdir(parents=True)
    (workspace_base / "apps" / APP / "owner-notes").write_text("x", encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


def test_a_first_use_cut_off_before_its_mark_is_finished_on_the_next(workspace_base) -> None:
    folder = workspace_base / "apps" / APP
    folder.mkdir(parents=True)
    # A first use stopped after making the folder, or mid-way through the mark.
    left = crew_api_conversations.WORK_FOLDER_MARK + ".new.cut-off"
    (folder / left).write_text("fac", "utf-8")
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    assert crew_api_conversations.workspace_roots(installed) == (str(folder),)
    assert sorted(os.listdir(folder)) == [crew_api_conversations.WORK_FOLDER_MARK, left]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_pipe_at_the_marks_name_is_refused_without_waiting(workspace_base) -> None:
    folder = workspace_base / "apps" / APP
    folder.mkdir(parents=True)
    os.mkfifo(folder / crew_api_conversations.WORK_FOLDER_MARK)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


def test_first_uses_at_once_all_get_the_work_folder(workspace_base) -> None:
    import concurrent.futures

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: crew_api_conversations.workspace_roots(installed), range(8)))
    assert got == [(str(workspace_base / "apps" / APP),)] * 8


def test_another_gateways_work_folder_is_not_this_ones(
    workspace_base, monkeypatch, tmp_path
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    crew_api_conversations.workspace_roots(installed)
    # A second gateway of the same account, with its own data home, the same App name.
    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path / "other-home")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"


def test_a_purge_deletes_the_work_folder_this_gateway_made(workspace_base) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    (Path(folder) / "proj").mkdir()
    crew_api_conversations.purge_work_folder(APP)
    assert os.listdir(workspace_base / "apps") == []
    # A later App under the name starts with an empty folder.
    assert crew_api_conversations.workspace_roots(installed) == (folder,)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]


def test_a_purge_finds_a_work_folder_made_under_the_default_root(tmp_path, monkeypatch) -> None:
    from kiro_crew.config import loader, loader_locations

    # The saved workspace root is blocked by a file, so the folder is made under the
    # default root; the purge must look there too.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    saved = tmp_path / "workspace_dir"
    saved.write_text(str(blocker / "ws"), encoding="utf-8")
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    monkeypatch.setattr(loader_locations, "_workspace_dir_file", lambda: saved)
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: tmp_path / "default")
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert folder.startswith(str((tmp_path / "default").resolve()))
    (Path(folder) / "proj").mkdir()
    crew_api_conversations.purge_work_folder(APP)
    assert not os.path.exists(folder)


def test_a_purge_deletes_a_work_folder_under_an_earlier_workspace_root(
    workspace_base, tmp_path, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (old,) = crew_api_conversations.workspace_roots(installed)
    (Path(old) / "proj").mkdir()
    # The owner moves the workspace root, then uninstalls the App with its data.
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    crew_api_conversations.purge_work_folder(APP)
    assert not os.path.exists(old)
    assert not os.path.exists(crew_api_conversations._work_folder_record(APP))


def test_a_mounted_turn_also_hides_an_earlier_roots_apps_folder(
    workspace_base, tmp_path, monkeypatch
) -> None:
    (old,) = crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app="x"))
    moved = (tmp_path / "moved").resolve()
    moved.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    roots = crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    screens = crew_api_conversations.workspace_screens(roots)
    assert set(screens) == {str(moved / "apps"), os.path.dirname(old)}


def test_a_purge_that_stops_partway_is_finished_by_the_next(workspace_base, monkeypatch) -> None:
    from kiro_crew import platform_compat

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    (Path(folder) / "proj").mkdir()
    real = platform_compat.rmtree_force
    monkeypatch.setattr(platform_compat, "rmtree_force", lambda path: False)
    crew_api_conversations.purge_work_folder(APP)
    (left,) = [n for n in os.listdir(workspace_base / "apps") if n.startswith(".purged-")]
    monkeypatch.setattr(platform_compat, "rmtree_force", real)
    crew_api_conversations.purge_work_folder(APP)
    assert os.listdir(workspace_base / "apps") == []
    assert not os.path.exists(crew_api_conversations._work_folder_record(APP))


def test_a_purge_leaves_a_copy_of_a_work_folder_it_did_not_make(
    workspace_base, tmp_path, monkeypatch
) -> None:
    import shutil

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # The owner copies the folder, mark and all, under a new workspace root.
    moved = (tmp_path / "moved").resolve()
    shutil.copytree(folder, moved / "apps" / APP)
    (moved / "apps" / APP / "owner-notes").write_text("x", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    # The copy carries the mark but not the gateway's record, so it grants no folder.
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    assert crew_api_conversations.purge_work_folder(APP)
    assert not os.path.exists(folder)
    assert sorted(os.listdir(moved / "apps" / APP)) == [
        crew_api_conversations.WORK_FOLDER_MARK,
        "owner-notes",
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break")
def test_a_work_folder_path_with_a_line_break_is_refused(tmp_path, monkeypatch) -> None:
    base = (tmp_path / "work\nspace").resolve()
    base.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(base))
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


def test_a_junction_at_the_work_folder_is_neither_granted_nor_purged(
    workspace_base, monkeypatch
) -> None:
    from kiro_crew import platform_compat

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    Path(folder, "owner-file").write_text("x", encoding="utf-8")
    # On Windows lstat reports a junction as a directory; it names another folder.
    monkeypatch.setattr(
        platform_compat,
        "lstat_is_name_surrogate",
        lambda info: info.st_ino == os.lstat(folder).st_ino,
    )
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)
    assert crew_api_conversations.purge_work_folder(APP)
    assert sorted(os.listdir(folder)) == [crew_api_conversations.WORK_FOLDER_MARK, "owner-file"]


def test_a_mark_that_cannot_be_read_keeps_the_record(workspace_base, monkeypatch) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    real_open = os.open

    def refused(path, *args, **kwargs):
        if str(path).endswith(crew_api_conversations.WORK_FOLDER_MARK):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", refused)
    assert crew_api_conversations.purge_work_folder(APP) is False
    monkeypatch.setattr(os, "open", real_open)
    assert folder in crew_api_conversations._recorded_work_folders(APP)
    assert crew_api_conversations.purge_work_folder(APP)
    assert not os.path.exists(folder)


def test_a_filesystem_without_hard_links_still_gets_a_mark(workspace_base, monkeypatch) -> None:
    def no_links(src, dst):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]
    assert crew_api_conversations.workspace_roots(installed) == (folder,)


def test_the_mark_fallback_never_replaces_another_gateways_mark(
    workspace_base, monkeypatch
) -> None:
    mark = crew_api_conversations.WORK_FOLDER_MARK

    def other_gateway_first(src, dst):
        # Another gateway publishes its mark first; this filesystem has no hard links.
        Path(dst).write_text("worker-app\n/other/data-home\n", encoding="utf-8")
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", other_gateway_first)
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    folder = workspace_base / "apps" / APP
    assert (folder / mark).read_text(encoding="utf-8") == "worker-app\n/other/data-home\n"


def test_a_purge_leaves_a_copy_put_at_the_work_folders_name(workspace_base) -> None:
    import shutil

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # The owner replaces the folder with a copy, mark included, and adds a file.
    shutil.copytree(folder, folder + "-copy")
    shutil.rmtree(folder)
    rename_with_retry(folder + "-copy", folder)
    Path(folder, "owner-notes").write_text("x", encoding="utf-8")
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)
    crew_api_conversations.purge_work_folder(APP)
    assert "owner-notes" in os.listdir(folder)


def test_a_work_folder_whose_device_number_changed_stays_the_apps(workspace_base) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    Path(folder, "proj").mkdir()
    # A remount (btrfs subvolume, NFS, a bind mount) reports another st_dev, same inode.
    info = os.lstat(folder)

    def remounted() -> None:
        os.unlink(crew_api_conversations._work_folder_record(APP))
        with crew_api_conversations._WORK_FOLDER_LOCK:
            crew_api_conversations._remember_work_folder(
                folder, APP, (info.st_dev + 1, info.st_ino)
            )

    remounted()
    assert crew_api_conversations.workspace_roots(installed) == (folder,)
    remounted()
    assert crew_api_conversations.purge_work_folder(APP)
    assert os.listdir(workspace_base / "apps") == []
    assert not os.path.exists(crew_api_conversations._work_folder_record(APP))


def test_a_purge_reports_a_copy_at_the_work_folders_name_as_left(workspace_base) -> None:
    import shutil

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    shutil.copytree(folder, folder + "-copy")
    shutil.rmtree(folder)
    rename_with_retry(folder + "-copy", folder)
    assert crew_api_conversations.purge_work_folder(APP) is False
    assert folder in crew_api_conversations._recorded_work_folders(APP)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]


def test_a_purge_leaves_a_folder_this_gateway_did_not_make(workspace_base) -> None:
    folder = workspace_base / "apps" / APP
    folder.mkdir(parents=True)
    (folder / "owner-notes").write_text("x", encoding="utf-8")
    crew_api_conversations.purge_work_folder(APP)
    assert os.listdir(folder) == ["owner-notes"]
    crew_api_conversations.purge_work_folder("missing-app")


def test_a_linked_work_folder_gives_no_mount(workspace_base, tmp_path) -> None:
    shared = tmp_path / "shared"
    (shared / "proj").mkdir(parents=True)
    (workspace_base / "apps").mkdir()
    os.symlink(shared, workspace_base / "apps" / APP)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    # Nothing was made through the link.
    assert sorted(os.listdir(shared)) == ["proj"]


def test_a_linked_apps_container_makes_nothing_through_it(workspace_base, tmp_path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, workspace_base / "apps")
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert os.listdir(elsewhere) == []


def test_a_work_folder_that_cannot_be_made_is_refused_not_a_crash(workspace_base) -> None:
    (workspace_base / "apps").write_text("not a folder", encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


@pytest.mark.asyncio
async def test_a_writable_mount_never_reopens_a_folder_the_app_sealed(
    client, root, monkeypatch
) -> None:
    a = os.path.join(root, "proj-a")
    monkeypatch.setattr(
        "kiro_crew.sandbox_tiers.app_declared_readonly_targets",
        lambda app, builtin, mode: (a,),
    )
    got, body = await _make(client, {"mounts": [{"path": a, "access": "read_write"}]})
    assert (got, body["error"]["code"]) == (403, "mount_forbidden")
    b = os.path.join(root, "proj-b")
    got, _body = await _make(client, {"mounts": [{"path": a}, {"path": b, "access": "read_write"}]})
    assert got == 200


def test_the_data_homes_hidden_leaves_are_forbidden(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.apps.credential_masks.declared_crew_leaves_for",
        lambda app, builtin: (f"apps/{app}/data/token.json",),
    )
    forbidden = crew_api_conversations.workspace_forbidden(SimpleNamespace(app=APP))
    real = str(tmp_path.resolve())
    assert os.path.join(real, "apps", APP, "data", "token.json") in forbidden
    assert os.path.join(real, "apps", "aws-control", "data") in forbidden
