"""Session control create: folder filing, model pins and empty-newborn saves.

Covers ``sc.create_session`` filing at birth: the slot and its birth metadata
carry ``folder_id``, a folder's or an ancestor's ``project_dir`` is inherited, an
unknown or mid-create-deleted folder fails with ``folder_not_found``, and an
app-scoped caller is refused despite a valid folder. A committed create un-hides a
hidden folder and a refused one does not. A requested ``model`` is pinned at birth;
a picker-refused, credential-shaped, over-long or bad-charset one fails the create.

``save_slot_off_loop`` on a message-less newborn persists re-filing, tags, a pin,
a close and a named ``memory_store``, reads slot state at write time, raises on an
unreadable record with ``best_effort=False`` and recreates no deleted file.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state
from redaction_structured_cases import github_classic
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.validation import MAX_SHORT_STRING

# ── session_create: filing at birth ─────────────────────────────────


def test_create_schema_bounds_the_folder_reference():
    """`folder` takes an id OR a human path, bounded like every folder ref.

    The two readings share no charset, so the schema checks only the length --
    the same contract `chat_folder_move_session.folder` carries. Over-length is
    refused at validation, before any resolution work.
    """
    from kiro_crew.validation import SESSION_CREATE_SCHEMA, ValidationError, validate_tool_args

    out = validate_tool_args({"folder": "aaaaaaaaaaaa"}, SESSION_CREATE_SCHEMA)
    assert out["folder"] == "aaaaaaaaaaaa", "an id-shaped reference must pass"
    out = validate_tool_args({"folder": "Goals/Q3 push"}, SESSION_CREATE_SCHEMA)
    assert out["folder"] == "Goals/Q3 push", "a '/'-separated human path must pass"
    out = validate_tool_args({}, SESSION_CREATE_SCHEMA)
    assert out["folder"] == "", "omitted means unfiled, not an error"
    with pytest.raises(ValidationError):
        validate_tool_args({"folder": "x" * 4097}, SESSION_CREATE_SCHEMA)


def _folder(state, fid: str, name: str, **extra):
    row = {"id": fid, "name": name, "parent_id": "", **extra}
    state._folders.append(row)
    return row


def test_create_files_the_slot_at_birth(tmp_path):
    """A named folder is applied at creation AND rides the birth metadata.

    The normal save skips an empty message window, so for an idle newborn the birth
    metadata line is the only durable record of the placement.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.folder_id == "fold00000001", "the slot must be filed, not left for a move"
    written = state.conversation_log.get_metadata(slot_history_key(child))
    assert written.get("folder_id") == "fold00000001", (
        "the placement must reach the persist-at-birth metadata -- the save path "
        "writes nothing for an empty session, so this line is the only record"
    )


def test_create_inherits_the_folders_project_dir(tmp_path):
    """A dispatched session filed in a project folder runs in that project."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    folder_project = tmp_path / "folder-project"
    folder_project.mkdir()
    _folder(
        state,
        "fold00000002",
        "Project",
        project_dir=str(folder_project),
    )

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000002")
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.workspace == caller.workspace
    assert child.project == str(folder_project.resolve())
    written = state.conversation_log.get_metadata(slot_history_key(child))
    assert written.get("project") == str(folder_project.resolve())


def test_create_inherits_an_ancestor_folders_project_dir(tmp_path):
    """Project inheritance follows the same nearest-ancestor rule as dashboard creation."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    folder_project = tmp_path / "ancestor-project"
    folder_project.mkdir()
    _folder(
        state,
        "fold00000003",
        "Project",
        project_dir=str(folder_project),
    )
    child_folder = _folder(state, "fold00000004", "Worker")
    child_folder["parent_id"] = "fold00000003"

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000004")
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.project == str(folder_project.resolve())


def test_a_create_without_a_folder_keeps_the_callers_project(tmp_path):
    """A dispatcher passes no ``folder``, so its worker works where it works.

    The caller sits in a project folder; the child is filed nowhere and still runs
    in the caller's project, in memory and in the birth metadata.
    """
    state = _make_state(tmp_path)
    caller_project = tmp_path / "caller-project"
    caller_project.mkdir()
    _folder(state, "fold00000005", "Ops", project_dir=str(caller_project))
    caller = _slot(state, "chat-1")
    caller.folder_id = "fold00000005"
    caller.project = str(caller_project.resolve())

    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))

    child = state.get_slot(created["target"])
    assert child is not None
    assert not child.folder_id
    assert child.project == str(caller_project.resolve())
    written = state.conversation_log.get_metadata(slot_history_key(child))
    assert written.get("project") == str(caller_project.resolve())


def test_an_explicit_folder_project_wins_over_the_callers(tmp_path):
    state = _make_state(tmp_path)
    caller_project = tmp_path / "caller-project"
    caller_project.mkdir()
    folder_project = tmp_path / "folder-project"
    folder_project.mkdir()
    _folder(state, "fold00000006", "Other", project_dir=str(folder_project))
    caller = _slot(state, "chat-1")
    caller.project = str(caller_project.resolve())

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000006")
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.project == str(folder_project.resolve())


# ── session_create over MCP: a folder inherited from the caller ──────────────


def _post_create(state, caller, body: dict):
    """``POST /api/session-control/create`` with *body*, as the caller's MCP process."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard.handlers import session_control as handlers_sc

    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/create"
    request.method = "POST"
    request.headers = {"X-Session-Key": _key(caller)}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def _json() -> dict:
        return dict(body)

    request.json = _json
    return asyncio.run(handlers_sc.api_session_control_create(request))


def _mcp_create(state, caller, args: dict) -> str:
    """``session_create`` as the caller's MCP process runs it, against the real route.

    The slot list and folder list the MCP resolver reads come from *state*.
    """
    import json

    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    routes = {
        "GET /api/chat/slots": [{"key": caller.key, "folder_id": caller.folder_id or ""}],
        "GET /api/chat/folders": lambda _req: [dict(f) for f in state._folders],
        "POST /api/session-control/create": lambda req: json.loads(
            _post_create(state, caller, req.body).text
        ),
    }
    ctx = ToolContext(InMemoryDashboardClient(routes), Caller.strict(_key(caller)))
    return TABLE.call("session_create", args, ctx)


def _filed_caller(tmp_path, folder_project: str):
    """A caller filed in a folder declaring *folder_project*, working in its own project."""
    state = _make_state(tmp_path)
    caller_project = tmp_path / "caller-worktree"
    caller_project.mkdir()
    _folder(state, "fold00000020", "Repo", project_dir=folder_project)
    caller = _slot(state, "chat-1")
    caller.folder_id = "fold00000020"
    caller.project = str(caller_project.resolve())
    return state, caller


def _only_child(state, caller):
    (child,) = [s for key, s in state._slots.items() if key != caller.key]
    return child


def test_an_inherited_folder_files_the_child_but_keeps_the_callers_project(tmp_path):
    """A conductor that switched to a worktree keeps its workers there.

    Mutation guard: let an inherited folder supply its project and the child runs in
    the folder's repository instead of the caller's worktree.
    """
    folder_project = tmp_path / "folder-repo"
    folder_project.mkdir()
    state, caller = _filed_caller(tmp_path, str(folder_project))

    out = _mcp_create(state, caller, {"title": "worker"})

    assert "filed in `Repo`" in out, out
    child = _only_child(state, caller)
    assert child.folder_id == "fold00000020"
    assert child.project == caller.project


def test_an_inherited_folder_with_an_invalid_project_still_creates(tmp_path):
    """The folder's project is not consulted, so a broken one refuses nothing."""
    state, caller = _filed_caller(tmp_path, str(tmp_path / "gone-repo"))

    out = _mcp_create(state, caller, {"title": "worker"})

    assert not out.startswith("Error"), out
    child = _only_child(state, caller)
    assert child.folder_id == "fold00000020"
    assert child.project == caller.project


def test_naming_the_callers_folder_gives_the_child_its_project(tmp_path):
    """An explicit folder, even the caller's own, supplies its project as before."""
    folder_project = tmp_path / "folder-repo"
    folder_project.mkdir()
    state, caller = _filed_caller(tmp_path, str(folder_project))

    out = _mcp_create(state, caller, {"title": "worker", "folder": "fold00000020"})

    assert "filed in `Repo`" in out, out
    child = _only_child(state, caller)
    assert child.folder_id == "fold00000020"
    assert child.project == str(folder_project.resolve())


def test_the_route_refuses_a_non_boolean_folder_inherited(tmp_path):
    """``"false"`` is truthy: a non-boolean must not choose the project rule."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    resp = _post_create(state, caller, {"title": "w", "folder_inherited": "false"})

    assert resp.status == 400
    assert state.live_slot_count() == before


def test_an_inherited_folder_in_a_bots_home_files_the_child_nowhere(tmp_path):
    """As for a fork: a caller's folder in a Bot's home it may not write into.

    Mutation guard: inherit it as named and the create is refused
    ``mate_home_locked`` where a create with no folder always succeeded.
    """
    from kiro_crew.dashboard import mate_folders

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    home = {mate_folders.MATE_HOME_KEY: True, "owner_app": "mate:someone-else"}
    _folder(state, "home00000001", "Someone", **home)
    caller.folder_id = "home00000001"

    out = _mcp_create(state, caller, {"title": "worker"})

    assert not out.startswith("Error"), out
    assert "filed in" not in out, out
    assert _only_child(state, caller).folder_id == ""


def test_an_inherited_folder_deleted_since_the_read_files_the_child_nowhere(tmp_path):
    """The caller's folder went away between the MCP read and the create."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    created = asyncio.run(
        sc.create_session(
            state,
            caller_session_key=_key(caller),
            folder_id="gone00000001",
            folder_inherited=True,
        )
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.folder_id == ""


def test_a_caller_project_switch_mid_create_is_refused(tmp_path, monkeypatch):
    """The inherited project is re-checked at the late gate, like a folder project.

    A switch inside an await of the create would otherwise start the child in the
    caller's former project.
    """
    from kiro_crew.dashboard.session_control_parts import session_create as create_mod

    state = _make_state(tmp_path)
    first = tmp_path / "first-project"
    first.mkdir()
    second = tmp_path / "second-project"
    second.mkdir()
    caller = _slot(state, "chat-1")
    caller.project = str(first.resolve())
    real = create_mod._inherited_project_dir

    def _switch_after_read(raw, workspace):
        resolved = real(raw, workspace)
        caller.project = str(second.resolve())
        return resolved

    monkeypatch.setattr(create_mod, "_inherited_project_dir", _switch_after_read)

    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))

    assert refused.value.code == "caller_project_changed"
    assert list(state._slots) == [caller.key], "the refused create must allocate nothing"


def test_the_validated_project_is_the_one_the_late_gate_compares(tmp_path, monkeypatch):
    """A-to-B-to-A during the create must not start the child in B.

    The helper validates the snapshot it is handed and never re-reads the slot, so
    the late gate's equality check compares against the very value the child gets.
    """
    from kiro_crew.dashboard.session_control_parts import session_create as create_mod

    state = _make_state(tmp_path)
    first = tmp_path / "first-project"
    first.mkdir()
    second = tmp_path / "second-project"
    second.mkdir()
    caller = _slot(state, "chat-1")
    caller.project = str(first.resolve())
    real = create_mod._inherited_project_dir

    def _flip_and_back(raw, workspace):
        caller.project = str(second.resolve())
        resolved = real(raw, workspace)
        caller.project = str(first.resolve())
        return resolved

    monkeypatch.setattr(create_mod, "_inherited_project_dir", _flip_and_back)

    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.project == str(first.resolve())


@pytest.mark.parametrize("stored", ["", "relative/path", "/nonexistent/kc-project-gone"])
def test_a_caller_without_a_usable_project_gives_the_default(tmp_path, monkeypatch, stored):
    """An empty, relative or vanished caller project is not reused."""
    from kiro_crew.dashboard.session_control_parts import session_create as create_mod

    default = tmp_path / "workspace-default"
    default.mkdir()
    monkeypatch.setattr(create_mod, "default_project_dir", lambda _ws: str(default))
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    caller.project = stored

    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.project == str(default)


def test_create_refuses_an_unknown_folder(tmp_path):
    """An unresolvable folder refuses the WHOLE create, allocating nothing.

    The caller asked for a session filed in this folder; 'created but unfiled'
    would silently honor half of that. No session exists yet, so refusal loses
    nothing -- the same posture the move path takes on an unknown folder.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.create_session(state, caller_session_key=_key(caller), folder_id="nope00000000")
        )

    assert exc.value.code == "folder_not_found"
    assert state.live_slot_count() == before, "a refused create must not leave a slot behind"


def test_create_pins_the_requested_model_at_birth(tmp_path):
    """A named model is pinned on the slot AND rides the birth metadata.

    Same disk argument as the folder: an idle newborn's birth line is its only
    durable record, so a model set only in memory would come back as the default
    after a restart. The pick-generation bump is what makes it an explicit
    choice the fallback restore probe will not override.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), model="claude-sonnet-4.6")
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.model == "claude-sonnet-4.6"
    assert child._model_pick_gen == 1
    assert created["model"] == "claude-sonnet-4.6"
    written = state.conversation_log.get_metadata(slot_history_key(child))
    assert written.get("model") == "claude-sonnet-4.6"


def test_create_without_a_model_leaves_the_default(tmp_path):
    """Omitting `model` changes nothing: no pin, an empty metadata `model`, no pick bump."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.model == ""
    assert child._model_pick_gen == 0
    assert "model" not in created
    assert state.conversation_log.get_metadata(slot_history_key(child))["model"] == ""


def test_create_refuses_a_model_the_picker_refuses(tmp_path, monkeypatch):
    """The picker's own guard decides, and a refusal allocates nothing."""
    import kiro_crew.dashboard.chat_handlers as ch

    monkeypatch.setattr(
        ch, "_model_rejected_reason", lambda name, provider=None: f"{name} is display-only"
    )
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.create_session(state, caller_session_key=_key(caller), model="fable-5-1m"))

    assert exc.value.code == "model_rejected"
    assert state.live_slot_count() == before, "a refused create must not leave a slot behind"


def test_create_refuses_a_credential_shaped_model(tmp_path):
    credential_shaped_id = github_classic(seed=24)
    assert sc.redact(credential_shaped_id) != credential_shaped_id
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.create_session(
                state,
                caller_session_key=_key(caller),
                model=credential_shaped_id,
            )
        )

    assert exc.value.code == "model_rejected"
    assert credential_shaped_id not in exc.value.message
    assert state.live_slot_count() == before, "a refused create must not leave a slot behind"


@pytest.mark.parametrize(
    "bad_model",
    ["x y", "a" * (MAX_SHORT_STRING + 1)],
    ids=["bad-charset", "over-length"],
)
def test_create_refuses_an_unbounded_or_bad_charset_model(tmp_path, bad_model):
    """The HTTP route does not run SESSION_CREATE_SCHEMA, so create bounds model itself."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.create_session(state, caller_session_key=_key(caller), model=bad_model))

    assert exc.value.code == "model_rejected"
    assert bad_model not in exc.value.message
    assert state.live_slot_count() == before, "a refused create must not leave a slot behind"


def test_a_folder_deleted_mid_create_is_refused_under_the_lock(tmp_path, monkeypatch):
    """Folder existence is decided under the folder-store lock, late.

    `create_session` suspends before the allocation, where a delete can land, so
    existence is read under the lock (`state.read_folders`) just before the re-gate.
    The delete is simulated inside the project-dir resolution.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    def _delete_folder_then_resolve(_workspace):
        # Stand in for the interleaving: the delete lands while the project
        # directory is still being resolved off-loop.
        state._folders[:] = [f for f in state._folders if f["id"] != "fold00000001"]
        return str(tmp_path)

    monkeypatch.setattr(sc, "default_project_dir", _delete_folder_then_resolve)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
        )
    assert exc.value.code == "folder_not_found"


def test_filing_at_birth_unhides_the_folder_like_a_move(tmp_path):
    """Model-B semantics apply at create exactly as they do on a move.

    Moving a session into a hidden folder un-hides it (`_unhide_folder`), so a
    session filed at creation must not land invisibly inside a folder the user
    cannot see -- that would be a session the sidebar hides by construction.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    row = _folder(state, "fold00000001", "Goal", hidden=True)

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )

    assert state.get_slot(created["target"]).folder_id == "fold00000001"
    assert row["hidden"] is False, "filing into a hidden folder must un-hide it"


def test_a_folder_cannot_smuggle_creation_past_the_caller_refusals(tmp_path):
    """Caller eligibility precedes every folder consideration.

    The move path's app-ownership rule never has to run here because an
    app-scoped caller cannot create a session at all -- that refusal is the
    guard the filing inherits, and it must keep firing FIRST so the folder
    argument cannot become a probe for folder existence.
    """
    state = _make_state(tmp_path)
    app_caller = _slot(state, "chat-app")
    app_caller._app = "some-app"
    _folder(state, "fold00000001", "Goal")

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.create_session(state, caller_session_key=_key(app_caller), folder_id="fold00000001")
        )
    assert (
        exc.value.code == "app_scoped_caller"
    ), "the caller refusal must precede folder handling -- not folder_not_found"


def test_a_refused_create_leaves_a_hidden_folder_hidden(tmp_path, monkeypatch):
    """No durable folder-tree mutation may survive a refused create.

    The un-hide persists `hidden = False`, and the re-gate can still refuse after the
    folder was confirmed, so the un-hide must come after it. Simulated by the caller
    closing mid-create.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    row = _folder(state, "fold00000001", "Goal", hidden=True)

    def _close_caller_then_resolve(_workspace):
        state._slots.pop(caller.key, None)
        return str(tmp_path)

    monkeypatch.setattr(sc, "default_project_dir", _close_caller_then_resolve)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
        )
    assert exc.value.code == "caller_not_open"
    assert row["hidden"] is True, "a refused create must not un-hide the folder"


def test_moving_an_empty_newborn_before_its_first_message_survives_a_restart(tmp_path):
    """A filed-at-birth session that is re-filed while still empty persists it.

    The folder routes persist via `save_slot_off_loop(force=True)`, whose full save
    writes nothing for a message-less slot; without the metadata merge a restart would
    restore the birth placement.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")
    _folder(state, "fold00000002", "Other")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])

    # The user drags it into another folder before any message lands.
    child.folder_id = "fold00000002"
    asyncio.run(save_slot_off_loop(state, child, force=True))
    moved = state.conversation_log.get_metadata(slot_history_key(child))
    assert moved.get("folder_id") == "fold00000002", "the move must overwrite the birth filing"

    # And unfiling durably clears it (a falsy value reads as unfiled).
    child.folder_id = ""
    asyncio.run(save_slot_off_loop(state, child, force=True))
    unfiled = state.conversation_log.get_metadata(slot_history_key(child))
    assert not unfiled.get("folder_id"), "unfiling must not resurrect the birth filing"

    # An ordinary empty tab has no metadata line, and a forced save must not
    # materialize one -- a session with no line does not survive a restart, so
    # there is nothing to reconcile.
    plain = _slot(state, "chat-plain")
    asyncio.run(save_slot_off_loop(state, plain, force=True))
    meta, readable = state.conversation_log.get_metadata_status(slot_history_key(plain))
    assert readable and not meta, "no metadata line may be invented for a plain empty tab"


def test_metadata_mutations_on_an_empty_newborn_survive_a_restart(tmp_path):
    """Tags and a pin acknowledged before the first message persist.

    For a message-less newborn those routes persist only through the empty-window
    merge. The merge cannot delete a key, so untag/unpin write falsy values that
    rehydrate reads as cleared.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])

    # The user tags, pins, mode-switches, and binds it before any message lands.
    child.tags = ["tag00000001"]
    child.pinned = True
    child.mode = "design-critique"
    child._artifact = "my-artifact"
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("tags") == ["tag00000001"], "an acknowledged tag must reach disk"
    assert meta.get("pinned") is True, "an acknowledged pin must reach disk"
    assert meta.get("mode") == "design-critique", "an acknowledged mode switch must reach disk"
    assert meta.get("artifact") == "my-artifact", "an acknowledged binding must reach disk"
    assert meta.get("folder_id") == "fold00000001", "the merge must not drop the birth filing"

    # And the clears are explicit -- a restart must not resurrect them.
    child.tags = []
    child.pinned = False
    child.mode = ""
    child._artifact = ""
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("tags") == [], "untagging must overwrite the persisted tags"
    assert not meta.get("pinned"), "unpinning must overwrite the persisted pin"
    assert not meta.get("mode"), "a mode reset must overwrite the persisted mode"
    assert not meta.get("artifact"), "an unbind must overwrite the persisted binding"


def test_the_empty_window_merge_mirrors_the_full_saves_slot_owned_fields(tmp_path):
    """Drift guard: every restart-relevant slot-owned field survives the merge.

    Keyed to ``SLOT_OWNED_META_KEYS``, so a field added to the full save fails here.
    Exclusions are keys the merge writes only when the slot carries them.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.history import SLOT_OWNED_META_KEYS

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])

    child.tags = ["tag00000001"]
    child.pinned = True
    child.mode = "design-critique"
    child._artifact = "my-artifact"
    child.reasoning_effort = "high"
    child.color_index = 3
    child.title = "Pinned title"
    child._titled = True
    child._title_origin = "user"
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))

    # History-layer bookkeeping the merge must NOT touch, the closed pair
    # (exercised by its own test), and identity fields a plain user newborn
    # does not carry.
    excluded = {
        "_type",
        "created_at",
        "last_consolidated",
        "closed",
        "closed_at",
        "closed_id",
        "app",
        "forked_from",
        "forked_from_created_at",
        # Fork-only lineage: set only beside forked_from, so a plain newborn has none.
        "fork_point_mid",
        "fork_copy_end_mid",
        "fork_point_ts",
        "fork_direction",
        "linked_session_key",
        # The relay-archive binding, written all-three-or-none by both the
        # full save and the merge. A plain local newborn carries none of it.
        "executor",
        "instance_id",
        "remote_slot",
        # Written only for a NON-DEFAULT memory store, because absence is what
        # means "the global store" -- so a newborn on the default store must NOT
        # carry it, and writing "default" here would make a session that predates
        # per-agent memory stores read differently from one saved today. The
        # named-store half is pinned by the next test, which is the direction that
        # can lose data: the key is slot-owned, so a merge that failed to write it
        # would drop the binding and silently return that session to the global
        # store.
        "memory_store",
        # Written only while the session tracks a change (or the line already has
        # the key), so a newborn's line stays as it was before the list existed.
        # The next test but one pins the merge writing it.
        "tracked_changes",
    }
    for key in sorted(SLOT_OWNED_META_KEYS - excluded):
        assert key in meta, f"slot-owned field {key!r} missing after an empty-window forced save"
    assert meta.get("artifact") == "my-artifact"
    assert meta.get("reasoning_effort") == "high"
    assert meta.get("color_index") == 3
    assert meta.get("title") == "Pinned title"
    assert meta.get("title_origin") == "user"
    from kiro_crew.context import store_of_session

    assert (
        store_of_session(state.conversation_log, slot_history_key(child)) == ""
    ), "a newborn on the default store names no silo"


def test_the_empty_window_merge_keeps_a_named_memory_store(tmp_path):
    """A crew's silo must survive the merge, and the default must stay absent.

    ``carry_unowned_metadata`` does not keep slot-owned keys, and a lost store silently
    merges the crew into global memory. Both directions matter: rebinding to the
    default store depends on absence.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    child = state.get_slot(created["target"])

    child.memory_store = "coding"
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("memory_store") == "coding"

    # Rebinding to the default RETRACTS it. The merge cannot delete a key, so the
    # cleared form is a falsy value; what must hold is that the consolidator
    # resolves it to the global store again.
    from kiro_crew.context import store_of_session

    child.memory_store = "default"
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert not meta.get("memory_store"), meta.get("memory_store")
    assert store_of_session(state.conversation_log, slot_history_key(child)) == ""


def test_the_empty_window_merge_keeps_and_clears_the_tracked_changes(tmp_path):
    """A newborn's tracked change survives the merge, and an emptied list clears it."""
    from kiro_crew.dashboard import tracked_changes as tc
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    child = state.get_slot(created["target"])

    assert tc.record_tracked_change(child, "https://github.com/acme/widgets/pull/7", "created")
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert [e["url"] for e in meta["tracked_changes"]] == ["https://github.com/acme/widgets/pull/7"]

    # The merge cannot delete a key, so an emptied list is written as [].
    assert tc.drop_on_clear(child)
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta["tracked_changes"] == []


def test_the_empty_window_merge_writes_a_forks_parent_identity(tmp_path):
    """The parent transcript a fork was copied from is slot-owned, like the link."""
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    child = state.get_slot(created["target"])

    child.forked_from = "dashboard:chat-1"
    child.forked_from_created_at = "2026-10-01T09:00:00+00:00"
    asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert (meta.get("forked_from"), meta.get("forked_from_created_at")) == (
        "dashboard:chat-1",
        "2026-10-01T09:00:00+00:00",
    )


@pytest.mark.asyncio
async def test_an_empty_window_forced_save_preserves_the_last_copied_row(tmp_path):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    parent = _slot(state, "chat-1")
    parent.append("user", "Count the cards", "msg msg-u")
    parent.drain()
    await save_slot_off_loop(state, parent, force=True, best_effort=False)
    forked = await sc.fork_session(state, caller_session_key=_key(parent))
    child = state.get_slot(forked["target"])
    marker = child.messages[-1]["meta"]["mid"]
    assert child.fork_copy_end_mid == marker

    child.messages.clear()
    # Distinguish writing the slot's marker from leaving its birth metadata alone.
    await asyncio.to_thread(
        state.conversation_log.update_metadata, _key(child), {"fork_copy_end_mid": ""}
    )
    assert await save_slot_off_loop(state, child, force=True, best_effort=False)
    assert state.conversation_log.get_metadata(_key(child))["fork_copy_end_mid"] == marker


def test_the_empty_window_merge_reads_slot_state_at_write_time(tmp_path):
    """The merged fields are evaluated under the history lock, not snapshotted.

    Concurrent force-saves commit in either order, so a pre-lock snapshot could revert
    a newer mutation. A slot change landing before the locked write must reach disk.
    """
    from unittest.mock import patch

    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])

    real = state.conversation_log.update_metadata_if

    def _mutate_then_write(key, fields, guard, **kwargs):
        # Simulates a concurrent pin committing between this save's call and
        # its locked write: the merge must pick up the NEW value.
        child.pinned = True
        return real(key, fields, guard, **kwargs)

    child.pinned = False
    with patch.object(state.conversation_log, "update_metadata_if", _mutate_then_write):
        asyncio.run(save_slot_off_loop(state, child, force=True))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("pinned") is True, "the merge must write the slot state current at lock time"


def test_closing_an_empty_newborn_does_not_resurrect_it_open(tmp_path):
    """A close acknowledged for a message-less newborn persists to its line.

    Birth metadata made empty sessions durable -- without the closed merge the
    line stays open-shaped and the next restart resurrects a tab the user
    dismissed.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])

    asyncio.run(save_slot_off_loop(state, child, closed=True, closed_at=123.0))
    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("closed") is True, "the close must reach the birth metadata line"
    assert meta.get("closed_at") == 123.0, "the close instant must be the caller-supplied one"


def test_an_unreadable_record_fails_the_empty_window_merge_loudly(tmp_path):
    """A merge skipped because the record could not be READ must raise.

    Swallowing it would report a close as durable and a restart would resurrect the
    tab. The by-design skip (guard ran, record empty) stays silent.
    """
    from unittest.mock import patch

    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])

    def _unreadable(key, fields, guard, **_kwargs):
        # Mirrors update_metadata_if's fail-closed path: guard NOT invoked.
        return False

    with patch.object(state.conversation_log, "update_metadata_if", _unreadable):
        with pytest.raises(Exception):
            asyncio.run(save_slot_off_loop(state, child, closed=True, best_effort=False))

    # The by-design skip stays silent: a plain empty tab has no metadata line,
    # the guard runs, sees an empty record, and refuses without error.
    plain = _slot(state, "chat-plain2")
    assert asyncio.run(save_slot_off_loop(state, plain, force=True, best_effort=False)) is True


def test_an_unhide_failure_does_not_fail_a_committed_create(tmp_path, monkeypatch):
    """The Model-B un-hide is best-effort once the create has committed.

    By the time it runs, the slot is published and persisted at birth -- a
    folder-store write failure propagating from here would return 500 for a
    session that EXISTS, and the caller's natural retry would create a
    duplicate.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal", hidden=True)

    async def _boom(_state, _fid):
        raise RuntimeError("folder store write failed")

    monkeypatch.setattr(sc, "_unhide_folder", _boom)

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )

    child = state.get_slot(created["target"])
    assert child is not None, "the committed create must be reported as a success"
    assert child.folder_id == "fold00000001"
    written = state.conversation_log.get_metadata(slot_history_key(child))
    assert written.get("folder_id") == "fold00000001", "the filing itself must have landed"


def test_the_empty_window_merge_cannot_resurrect_a_deleted_session(tmp_path):
    """The existence guard and the merge run under ONE lock.

    The plain update is an upsert, so check-then-write could recreate a file deleted in
    between; `update_metadata_if` decides inside the cross-process lock.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    child = state.get_slot(created["target"])
    history_key = slot_history_key(child)
    path = state.conversation_log._path(history_key)
    assert path.exists(), "birth metadata must be on disk before the deletion"

    # A permanent deletion lands, then the racing forced save arrives.
    path.unlink()
    child.folder_id = ""
    asyncio.run(save_slot_off_loop(state, child, force=True))

    assert not path.exists(), "the merge must not resurrect a deleted session file"


def test_a_crew_mode_root_creates_its_worker_outside_the_persons_folders(tmp_path, request):
    """The server drops a Crew Mode caller's folder, whoever sent it (``crew_mode``)."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    caller.agent_kind = "template"
    # The caller's own agent is the configured Crew Mode conductor, so the case does
    # not depend on a conductor spec being installed in the test home.
    from types import SimpleNamespace

    from kiro_crew import crew_mode

    caller.agent = "kirocrew"
    # The chat turned Crew Mode on: its root slot carries the stamp.
    caller.crew_mode_agent = caller.agent
    crew_mode.remember(SimpleNamespace(agent=SimpleNamespace(crew_mode_agent="kirocrew")))
    request.addfinalizer(
        lambda: crew_mode.remember(SimpleNamespace(agent=SimpleNamespace(crew_mode_agent="")))
    )
    folder_project = tmp_path / "goal-project"
    folder_project.mkdir()
    _folder(state, "fold00000001", "Goal", project_dir=str(folder_project))

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )

    child = state.get_slot(created["target"])
    assert child is not None
    assert not child.folder_id
    assert created.get("folder_ignored") == "crew_mode"
    assert created.get("crew_mode") is True
    # Not filed, but the folder still gives the worker its project directory, so it
    # does its work in the folder's repository rather than the workspace default.
    assert child.project == str(folder_project.resolve())

    # A worker of that root is held to the same rule for the sessions IT opens.
    grandchild = asyncio.run(
        sc.create_session(state, caller_session_key=_key(child), folder_id="fold00000001")
    )
    assert not state.get_slot(grandchild["target"]).folder_id
    assert grandchild.get("folder_ignored") == "crew_mode"


@pytest.mark.parametrize("conductor", [True, False], ids=["crew-mode", "plain"])
@pytest.mark.parametrize("folder_id", ["", "fold00000002"], ids=["inherited", "named"])
def test_fork_filing_respects_the_callers_crew_mode_tree(
    tmp_path, monkeypatch, conductor, folder_id
):
    """Crew workers are unfiled at birth; plain forks keep normal folder inheritance."""
    from kiro_crew import crew_mode
    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    caller.agent_kind = "template"
    caller.agent = "kirocrew"
    if conductor:
        caller.crew_mode_agent = caller.agent
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    monkeypatch.setattr(crew_mode, "_configured", "kirocrew" if conductor else "other-conductor")
    _folder(state, "fold00000001", "Parent", hidden=True)
    named_folder = _folder(state, "fold00000002", "Requested", hidden=True)
    caller.folder_id = "fold00000001"
    caller.append("user", "Split this investigation", "msg msg-u")
    caller.append("assistant", "Investigation context", "msg msg-a")
    caller.drain()
    _save_slot_to_history(state, caller, closed=False)
    caller._resumed_count = len(caller.messages)
    caller._disk_window_len = len(caller.messages)
    caller._dirty = False
    birth_folders = []
    real_save = chat_fork.save_slot_off_loop

    async def _save(st, slot, *args, **kwargs):
        if slot is not caller:
            birth_folders.append(slot.folder_id)
        return await real_save(st, slot, *args, **kwargs)

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", _save)
    forked = asyncio.run(
        sc.fork_session(state, caller_session_key=_key(caller), folder_id=folder_id)
    )

    child = state.get_slot(forked["target"])
    expected_folder = "" if conductor else folder_id or caller.folder_id
    assert child is not None
    assert child.folder_id == expected_folder
    assert birth_folders == [expected_folder], "the first save must already have the final filing"
    written = state.conversation_log.get_metadata(slot_history_key(child))
    assert (written.get("folder_id") or "") == expected_folder
    assert forked["folder_id"] == (expected_folder or None)
    assert caller.folder_id == "fold00000001"
    if conductor:
        assert forked.get("crew_mode") is True
        assert forked.get("folder_ignored") == ("crew_mode" if folder_id else None)
        assert named_folder["hidden"] is True
    else:
        assert "crew_mode" not in forked
        assert "folder_ignored" not in forked


def test_a_plain_caller_still_files_its_child(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _folder(state, "fold00000001", "Goal")
    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )
    assert state.get_slot(created["target"]).folder_id == "fold00000001"
    assert "folder_ignored" not in created
    assert "crew_mode" not in created


def _unstamped_conductor_root(state, monkeypatch):
    """A root chat on the configured conductor that never turned Crew Mode on."""
    from kiro_crew import crew_mode

    caller = _slot(state, "chat-1")
    caller.agent_kind = "template"
    caller.agent = "kirocrew"
    caller.crew_mode_agent = ""
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    monkeypatch.setattr(crew_mode, "_configured", "kirocrew")
    assert crew_mode.slot_is_crew_mode_root(caller)
    return caller


def test_an_unstamped_conductor_root_still_files_its_child(tmp_path, monkeypatch):
    """Folder effects follow the root's stamp, not the conductor template alone."""
    from kiro_crew import crew_mode

    state = _make_state(tmp_path)
    caller = _unstamped_conductor_root(state, monkeypatch)
    _folder(state, "fold00000001", "Goal")

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), folder_id="fold00000001")
    )

    child = state.get_slot(created["target"])
    assert child.folder_id == "fold00000001"
    assert "folder_ignored" not in created
    assert "crew_mode" not in created
    # The row stamps still mark the tree: only the folder rule reads the stamp.
    assert crew_mode.slot_in_crew_tree(state._slots, child.key)
    assert not crew_mode.slot_in_turned_on_tree(state._slots, child.key)

    grandchild = asyncio.run(
        sc.create_session(state, caller_session_key=_key(child), folder_id="fold00000001")
    )
    assert state.get_slot(grandchild["target"]).folder_id == "fold00000001"
    assert "folder_ignored" not in grandchild


def test_an_unstamped_conductor_roots_fork_inherits_its_folder(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    state = _make_state(tmp_path)
    caller = _unstamped_conductor_root(state, monkeypatch)
    _folder(state, "fold00000001", "Parent")
    caller.folder_id = "fold00000001"
    caller.append("user", "Split this investigation", "msg msg-u")
    caller.append("assistant", "Investigation context", "msg msg-a")
    caller.drain()
    _save_slot_to_history(state, caller, closed=False)
    caller._resumed_count = len(caller.messages)
    caller._disk_window_len = len(caller.messages)
    caller._dirty = False

    forked = asyncio.run(sc.fork_session(state, caller_session_key=_key(caller)))

    assert state.get_slot(forked["target"]).folder_id == "fold00000001"
    assert forked["folder_id"] == "fold00000001"
    assert "crew_mode" not in forked
    assert "folder_ignored" not in forked


def test_turned_on_tree_reads_the_root_rows_stamp():
    from kiro_crew import crew_mode

    stamped = {"key": "r1", "crew_mode_root": True, "crew_mode_agent": "kirocrew"}
    unstamped = {"key": "r2", "crew_mode_root": True, "crew_mode_agent": ""}
    rows = {
        "r1": stamped,
        "r2": unstamped,
        "w1": {"key": "w1", "crew_root": "r1"},
        "w2": {"key": "w2", "crew_root": "r2"},
        "w3": {"key": "w3", "crew_root": "closed-root"},
        "p": {"key": "p"},
    }
    assert crew_mode.row_in_turned_on_tree(rows["r1"], rows)
    assert crew_mode.row_in_turned_on_tree(rows["w1"], rows)
    assert not crew_mode.row_in_turned_on_tree(rows["r2"], rows)
    assert not crew_mode.row_in_turned_on_tree(rows["w2"], rows)
    assert not crew_mode.row_in_turned_on_tree(rows["w3"], rows)
    assert not crew_mode.row_in_turned_on_tree(rows["p"], rows)
    assert not crew_mode.row_in_turned_on_tree(None, rows)
