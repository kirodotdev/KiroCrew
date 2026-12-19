"""``session_create`` on the kirocrew-dashboard server, and its advertised tool set.

The model id, the agent-kind selection and the folder a new session is filed in
reach the create route as asked; the server advertises its whole tool set. Each
case runs one tools/call frame through ``mcp_dashboard.TABLE`` against an
in-memory dashboard.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_dashboard_folders_helpers import (
    _call,
    _minting_post,
    _reads,
    _slots_with_caller,
    _writes,
)

from kiro_crew.mcp_dashboard import _list_tools
from kiro_crew.mcp_tools.table import Caller

#: The reads a create makes for an unfiled caller, which inherits no folder.
_UNFILED = _reads(slots=_slots_with_caller())


class TestSessionCreateModel:
    """`session_create.model` — the model id reaches the create route verbatim."""

    def test_model_rides_the_create_payload(self) -> None:
        created = {"target": "chat-9-900", "title": "worker", "model": "claude-sonnet-4.6"}
        out, dash = _call(
            "session_create",
            {"title": "worker", "model": "claude-sonnet-4.6"},
            {**_UNFILED, "POST /api/session-control/create": created},
        )
        (post,) = _writes(dash)
        assert post.path == "/api/session-control/create"
        assert post.body["model"] == "claude-sonnet-4.6"
        assert "claude-sonnet-4.6" in out

    def test_omitted_model_sends_no_key(self) -> None:
        _, dash = _call(
            "session_create",
            {"title": "w"},
            {
                **_UNFILED,
                "POST /api/session-control/create": {"target": "chat-9-900", "title": "w"},
            },
        )
        assert "model" not in dash.requests[-1].body

    def test_a_malformed_model_is_refused_before_any_call(self) -> None:
        out, dash = _call("session_create", {"title": "w", "model": "x; rm -rf"}, {})
        assert out.startswith("Error: model:")
        assert dash.requests == []


class TestSessionCreateAgentKind:
    """`session_create.agent_kind` — the selection namespace rides the payload, and a
    `memory_delegation_denied` refusal tells the caller what it can actually do.

    The wire refusal names neither store nor member, so the tool reply names the two
    real remedies: re-send as a template dispatch, or use the owner's own tab.
    """

    _DENIED = {
        "error": "cannot verify delegation within the caller's memory assignment",
        "code": "memory_delegation_denied",
    }

    def test_agent_kind_rides_the_create_payload(self) -> None:
        created = {"target": "chat-9-900", "title": "worker"}
        _, dash = _call(
            "session_create",
            {"title": "worker", "agent": "kirocrew-worker", "agent_kind": "template"},
            {**_UNFILED, "POST /api/session-control/create": created},
        )
        (post,) = _writes(dash)
        assert post.body["agent"] == "kirocrew-worker"
        assert post.body["agent_kind"] == "template"

    def test_omitted_agent_kind_sends_no_key(self) -> None:
        _, dash = _call(
            "session_create",
            {"title": "w", "agent": "kirocrew-worker"},
            {
                **_UNFILED,
                "POST /api/session-control/create": {"target": "chat-9-900", "title": "w"},
            },
        )
        assert "agent_kind" not in dash.requests[-1].body

    @pytest.mark.parametrize("kind", ["crew", "member"])
    def test_a_kind_outside_the_set_is_refused_before_any_call(self, kind: str) -> None:
        # The set is `template` alone: a bare name already selects a member.
        out, dash = _call(
            "session_create", {"title": "w", "agent": "kirocrew-worker", "agent_kind": kind}, {}
        )
        assert out.startswith("Error:")
        assert "agent_kind" in out
        assert dash.requests == []

    def test_a_delegation_refusal_names_the_template_dispatch_and_the_owner(self) -> None:
        out, _ = _call(
            "session_create",
            {"title": "worker", "agent": "kirocrew-worker"},
            {**_UNFILED, "POST /api/session-control/create": self._DENIED},
        )
        assert out.startswith("Error: could not create a session:")
        assert "cannot verify delegation" in out
        assert 'agent_kind: "template"' in out
        assert "own chat tab" in out
        # The remedy says the binding is not a setting, so no caller goes looking
        # for one -- and it still names neither the store nor the member.
        assert "cannot be changed in Settings" in out
        assert "member-" not in out

    def test_a_refused_template_dispatch_points_at_the_owner_not_at_itself(self) -> None:
        out, _ = _call(
            "session_create",
            {"title": "worker", "agent": "kirocrew-worker", "agent_kind": "template"},
            {**_UNFILED, "POST /api/session-control/create": self._DENIED},
        )
        assert out.startswith("Error: could not create a session:")
        assert 'agent_kind: "template"' not in out
        assert "own chat tab" in out
        assert "start a new chat with this session's agent" in out
        assert "member-" not in out

    def test_a_refused_template_dispatch_does_not_promise_that_picking_the_agent_again_helps(
        self,
    ) -> None:
        # A chat that reaches this refusal has messages, so picking its agent again
        # is refused for a different member and never vouches for the same one. A
        # remedy that sends the owner to the picker is one that cannot work.
        out, _ = _call(
            "session_create",
            {"title": "worker", "agent": "kirocrew-worker", "agent_kind": "template"},
            {**_UNFILED, "POST /api/session-control/create": self._DENIED},
        )
        lowered = out.lower()
        for promise in ("re-select", "reselect", "re-bind", "rebind", "re-pick"):
            assert promise not in lowered
        assert "picking an agent again in this chat does not" in out

    def test_other_refusals_carry_no_remedy(self) -> None:
        out, _ = _call(
            "session_create",
            {"title": "worker", "agent": "kirocrew-worker"},
            {
                **_UNFILED,
                "POST /api/session-control/create": {
                    "error": "'kirocrew-worker' does not resolve to a configured agent",
                    "code": "agent_unresolved",
                },
            },
        )
        assert out == (
            "Error: could not create a session: 'kirocrew-worker' does not resolve to a "
            "configured agent"
        )

    def test_the_preflight_refusal_carries_the_same_remedy(self) -> None:
        # The dry-run probe that guards the folder walk renders the same refusal
        # text as the real create, remedy included, with nothing created.
        out, dash = _call(
            "session_create",
            {"title": "worker", "agent": "kirocrew-worker", "folder": "Goal/kirocrew-worker"},
            {
                **_reads(),
                "POST /api/session-control/create": self._DENIED,
                "POST /api/chat/folders": _minting_post(),
            },
        )
        assert out.startswith("Error: could not create a session:")
        assert "(no folder was created)" in out
        assert 'agent_kind: "template"' in out
        assert all(r.path != "/api/chat/folders" for r in _writes(dash))


class TestSessionCreateAutocompact:
    """`session_create.autocompact_pct` — the new session's own compaction threshold."""

    def test_autocompact_pct_rides_the_create_payload(self) -> None:
        created = {"target": "chat-9-900", "title": "worker", "autocompact_pct": 85.0}
        out, dash = _call(
            "session_create",
            {"title": "worker", "autocompact_pct": 85},
            {**_UNFILED, "POST /api/session-control/create": created},
        )
        (post,) = _writes(dash)
        assert post.path == "/api/session-control/create"
        assert post.body["autocompact_pct"] == 85
        assert "auto-compacting at 85%" in out

    def test_omitted_autocompact_pct_sends_no_key(self) -> None:
        out, dash = _call(
            "session_create",
            {"title": "w"},
            {
                **_UNFILED,
                "POST /api/session-control/create": {"target": "chat-9-900", "title": "w"},
            },
        )
        assert "autocompact_pct" not in dash.requests[-1].body
        assert "auto-compacting" not in out

    @pytest.mark.parametrize(("pct", "bound"), [(95, "<= 90"), (4, ">= 5")])
    def test_an_out_of_range_autocompact_pct_is_refused_before_any_call(
        self, pct: int, bound: str
    ) -> None:
        out, dash = _call("session_create", {"title": "w", "autocompact_pct": pct}, {})
        assert out.startswith("Error: autocompact_pct:")
        # The RANGE refused it, not an unknown-field refusal.
        assert bound in out
        assert dash.requests == []

    def test_the_folder_preflight_probe_carries_the_threshold(self) -> None:
        """The dry-run probe must ask about the SAME create, threshold included.

        A probe without it would pass a create the real call then refuses, after
        the tool had already created the missing folder segments.
        """
        made = {"id": "dddddddddddd", "name": "fresh", "parent_id": "aaaaaaaaaaaa"}
        _, dash = _call(
            "session_create",
            {"title": "worker", "folder": "kirocrew/fresh", "autocompact_pct": 85},
            {
                **_reads(),
                "POST /api/session-control/create": lambda req: (
                    {"ok": True}
                    if req.body.get("dry_run")
                    else {"target": "chat-9-900", "title": "worker", "autocompact_pct": 85.0}
                ),
                "POST /api/chat/folders": made,
            },
        )
        creates = [r for r in _writes(dash) if r.path == "/api/session-control/create"]
        probe, real = creates[0], creates[-1]
        assert probe.body.get("dry_run") is True
        assert probe.body["autocompact_pct"] == 85
        assert real.body["autocompact_pct"] == 85
        assert "dry_run" not in real.body


class TestSessionCreateFolder:
    """`session_create.folder` — filing atomic with creation.

    The folder resolves like `chat_folder_create`'s `parent` (missing segments are
    created), so the same tree-shaping gate applies. These cases cover the MCP half.
    """

    CREATED = {"target": "chat-9-900", "title": "worker", "folder_id": "bbbbbbbbbbbb"}

    def _routes(self, slots: list[dict] | None = None, **extra: Any) -> dict[str, Any]:
        return {
            **_reads(slots=slots),
            "POST /api/session-control/create": lambda req: (
                {"ok": True}
                if req.body.get("dry_run")
                else {**self.CREATED, "folder_id": req.body.get("folder_id", "")}
            ),
            **extra,
        }

    def test_files_at_creation_with_the_resolved_id(self) -> None:
        """One create, already carrying the folder id — filing is not a second call."""
        out, dash = _call(
            "session_create", {"title": "worker", "folder": "kirocrew/0811"}, self._routes()
        )
        (create,) = _writes(dash)
        assert create.path == "/api/session-control/create"
        assert create.body["folder_id"] == "bbbbbbbbbbbb"
        assert "folder_inherited" not in create.body, "a named folder supplies its project"
        assert "kirocrew/0811" in out

    def test_missing_segments_are_created_like_a_parent_ref(self) -> None:
        """mkdir -p over the reference, then the create rides the new leaf id."""
        made = {"id": "dddddddddddd", "name": "fresh", "parent_id": "aaaaaaaaaaaa"}
        out, dash = _call(
            "session_create",
            {"title": "worker", "folder": "kirocrew/fresh"},
            self._routes(**{"POST /api/chat/folders": made}),
        )
        create = _writes(dash)[-1]
        assert create.path == "/api/session-control/create"
        assert create.body["folder_id"] == "dddddddddddd"
        assert "created folder path" in out

    def test_a_worker_folder_below_a_slash_named_folder_is_filed_inside_it(self) -> None:
        """A conductor in a folder literally named ``a/b`` files workers under it.

        Its worker folder reference is ``a/b/<agent>``. Splitting every ``/``
        made a new top-level ``a`` > ``b`` pair for the workers instead.
        """
        tree = [{"id": "aaaaaaaaaaaa", "name": "a/b", "parent_id": ""}]
        made = {"id": "dddddddddddd", "name": "kirocrew-worker", "parent_id": "aaaaaaaaaaaa"}
        out, dash = _call(
            "session_create",
            {"title": "worker", "folder": "a/b/kirocrew-worker"},
            {
                **self._routes(),
                "GET /api/chat/folders": tree,
                "POST /api/chat/folders": made,
            },
        )
        folder_posts = [w.body for w in _writes(dash) if w.path == "/api/chat/folders"]
        assert folder_posts == [{"name": "kirocrew-worker", "parent_id": "aaaaaaaaaaaa"}]
        create = _writes(dash)[-1]
        assert create.path == "/api/session-control/create"
        assert create.body["folder_id"] == "dddddddddddd"
        assert "a/b/kirocrew-worker" in out

    def test_an_unresolvable_folder_refuses_the_whole_create(self) -> None:
        """No session may exist when the filing half cannot be honored.

        An id-shaped reference that does not exist is a lookup failure even
        under mkdir -p (ids are minted server-side), and 'created but unfiled'
        would silently honor half the request — so the create never fires.
        """
        out, dash = _call(
            "session_create", {"title": "worker", "folder": "ffffffffffff"}, self._routes()
        )
        assert out.startswith("Error:")
        assert "folder not found" in out
        assert _writes(dash) == []

    def test_folder_resolution_rides_the_tree_shaping_gate(self) -> None:
        """A caller the tree-shaping gate refuses cannot file-by-naming at create time.

        Resolution can create folders, so it reuses the tree-shaping gate. A cron
        caller passes the session-control gate (its key is verified) and is refused here.
        """
        out, dash = _call(
            "session_create",
            {"title": "worker", "folder": "kirocrew/0811"},
            self._routes(),
            Caller.strict("cron:job-1"),
        )
        assert out.startswith("Error: cannot establish what this caller is allowed to change")
        assert "filing a new session at creation is refused" in out
        assert _writes(dash) == []

    def test_no_folder_means_no_gate(self) -> None:
        """A plain create is not tree shaping and must not grow that refusal.

        The same cron caller the gate refuses above creates freely without a
        folder, and nothing reads the slot or folder lists.
        """
        out, dash = _call(
            "session_create", {"title": "worker"}, self._routes(), Caller.strict("cron:job-1")
        )
        assert not out.startswith("Error:")
        assert [r.route for r in dash.requests] == ["POST /api/session-control/create"]
        assert "folder_id" not in dash.requests[0].body

    def test_an_app_scoped_caller_cannot_leave_folder_segments_behind(self) -> None:
        """The endpoint refuses `app_scoped_caller`, so resolution must not run.

        An app can never complete session_create, so creating its folder would leave
        segments behind. The endpoint's own refusal stays authoritative.
        """
        out, dash = _call(
            "session_create",
            {"title": "worker", "folder": "kirocrew/fresh"},
            self._routes(slots=[{"key": "chat-1-100", "title": "Caller", "app": "some-app"}]),
        )
        assert out.startswith("Error:")
        assert "app-scoped" in out
        assert _writes(dash) == []

    def test_segment_creation_writes_under_the_gates_verified_key(self) -> None:
        """The gate's returned key is what the folder writes carry — its contract."""
        made = {"id": "dddddddddddd", "name": "fresh", "parent_id": "aaaaaaaaaaaa"}
        _, dash = _call(
            "session_create",
            {"title": "worker", "folder": "kirocrew/fresh"},
            self._routes(
                slots=[{"key": "gate-key", "title": "Gate"}],
                **{"POST /api/chat/folders": made},
            ),
            Caller.strict("dashboard:gate-key"),
        )
        # The create's dry run comes first (it refuses before any folder
        # exists); the folder write is the one request to the folder route.
        (folder_write,) = dash.sent("POST /api/chat/folders")
        assert folder_write.session_key == "dashboard:gate-key"


def _filed(req: Any) -> dict[str, str]:
    """The ``folder_id`` the create route answers with when it filed the session."""
    folder_id = req.body.get("folder_id")
    return {"folder_id": folder_id} if folder_id else {}


class TestSessionCreateFolderDefault:
    """`session_create.folder` relative to the caller's own folder.

    The default caller (``chat-1-100``) is filed in ``kirocrew`` (``aaaaaaaaaaaa``),
    which holds ``0811`` (``bbbbbbbbbbbb``).
    """

    def _routes(self, slots: list[dict] | None = None, **extra: Any) -> dict[str, Any]:
        return {
            **_reads(slots=slots),
            "POST /api/session-control/create": lambda req: (
                {"ok": True}
                if req.body.get("dry_run")
                else {"target": "chat-9-900", "title": "worker", **_filed(req)}
            ),
            **extra,
        }

    @staticmethod
    def _create(dash: Any) -> Any:
        return _writes(dash)[-1]

    def test_an_omitted_folder_files_the_session_in_the_callers_folder(self) -> None:
        out, dash = _call("session_create", {"title": "worker"}, self._routes())
        create = self._create(dash)
        assert create.path == "/api/session-control/create"
        assert create.body["folder_id"] == "aaaaaaaaaaaa"
        # The route keeps the caller's project for a folder it did not name.
        assert create.body["folder_inherited"] is True
        assert "filed in `kirocrew`" in out
        # Inheriting creates nothing.
        assert dash.sent("POST /api/chat/folders") == []

    def test_an_omitted_folder_from_an_unfiled_caller_stays_at_the_top_level(self) -> None:
        out, dash = _call(
            "session_create", {"title": "worker"}, self._routes(slots=_slots_with_caller())
        )
        assert "folder_id" not in self._create(dash).body
        assert "filed in" not in out

    def test_a_dot_slash_path_creates_its_folder_below_the_callers_folder(self) -> None:
        made = {"id": "dddddddddddd", "name": "task", "parent_id": "aaaaaaaaaaaa"}
        out, dash = _call(
            "session_create",
            {"title": "worker", "folder": "./task"},
            self._routes(**{"POST /api/chat/folders": made}),
        )
        (folder_write,) = dash.sent("POST /api/chat/folders")
        assert folder_write.body == {"name": "task", "parent_id": "aaaaaaaaaaaa"}
        assert self._create(dash).body["folder_id"] == "dddddddddddd"
        assert "created folder path: task" in out

    def test_a_dot_slash_path_reuses_an_existing_folder_below_the_callers_folder(self) -> None:
        _, dash = _call("session_create", {"title": "worker", "folder": "./0811"}, self._routes())
        assert dash.sent("POST /api/chat/folders") == []
        assert self._create(dash).body["folder_id"] == "bbbbbbbbbbbb"
        assert "folder_inherited" not in self._create(dash).body

    def test_a_dot_slash_path_from_an_unfiled_caller_resolves_at_the_top_level(self) -> None:
        _, dash = _call(
            "session_create",
            {"title": "worker", "folder": "./Travel"},
            self._routes(slots=_slots_with_caller()),
        )
        assert dash.sent("POST /api/chat/folders") == []
        assert self._create(dash).body["folder_id"] == "cccccccccccc"

    def test_a_slash_files_the_session_at_the_top_level(self) -> None:
        out, dash = _call("session_create", {"title": "worker", "folder": "/"}, self._routes())
        assert [r.route for r in dash.requests] == ["POST /api/session-control/create"]
        assert "folder_id" not in dash.requests[0].body
        assert not out.startswith("Error:")

    def test_a_slash_is_refused_by_session_fork_instead_of_silently_ignored(self) -> None:
        out, dash = _call(
            "session_fork",
            {"source": "chat-2-200", "title": "copy", "folder": "/"},
            {**self._routes(), "POST /api/session-control/fork": {"target": "chat-9-900"}},
        )
        assert out.startswith("Error:")
        assert "folder not found" in out
        assert dash.sent("POST /api/session-control/fork") == []

    def test_a_dot_slash_path_is_not_read_below_the_callers_folder_by_session_fork(
        self,
    ) -> None:
        # `./` is a create and dispatch path only: a fork resolves it as before.
        _, dash = _call(
            "session_fork",
            {"source": "chat-2-200", "title": "copy", "folder": "./0811"},
            {
                **self._routes(),
                "POST /api/chat/folders": _minting_post(),
                "POST /api/session-control/fork": {"target": "chat-9-900"},
            },
        )
        (fork,) = dash.sent("POST /api/session-control/fork")
        assert fork.body["folder_id"] != "bbbbbbbbbbbb"

    @pytest.mark.parametrize("filed", [{}, {"folder_id": "eeeeeeeeeeee"}], ids=["nowhere", "home"])
    def test_a_folder_the_route_did_not_file_in_is_not_named(self, filed: dict) -> None:
        reply = {"POST /api/session-control/create": {"target": "chat-9", "title": "w", **filed}}
        out, dash = _call("session_create", {"title": "worker"}, self._routes(**reply))
        assert self._create(dash).body["folder_id"] == "aaaaaaaaaaaa"
        assert "filed in" not in out, out

    def test_a_failed_slot_read_still_opens_the_session_at_the_top_level(self) -> None:
        refused = {"error": "slot list unavailable", "code": "unavailable"}
        out, dash = _call(
            "session_create", {"title": "worker"}, self._routes(**{"GET /api/chat/slots": refused})
        )
        assert not out.startswith("Error:"), out
        assert "folder_id" not in self._create(dash).body

    def test_an_absolute_path_is_still_resolved_from_the_top_level(self) -> None:
        _, dash = _call("session_create", {"title": "worker", "folder": "Travel"}, self._routes())
        assert self._create(dash).body["folder_id"] == "cccccccccccc"

    def test_a_crew_mode_caller_filed_in_a_folder_does_not_pass_it_on(self) -> None:
        crew_root = {
            "key": "chat-1-100",
            "title": "Conductor",
            "folder_id": "aaaaaaaaaaaa",
            "crew_mode_root": True,
            "crew_mode_agent": "kirocrew",
        }
        _, dash = _call("session_create", {"title": "worker"}, self._routes(slots=[crew_root]))
        assert "folder_id" not in self._create(dash).body

    def test_an_app_scoped_caller_inherits_no_folder(self) -> None:
        app_row = {"key": "chat-1-100", "folder_id": "aaaaaaaaaaaa", "app": "some-app"}
        _, dash = _call("session_create", {"title": "worker"}, self._routes(slots=[app_row]))
        assert "folder_id" not in self._create(dash).body

    def test_work_dispatch_files_its_worker_in_the_callers_folder(self) -> None:
        args = {
            "title": "Fix the flaky test",
            "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
            "agent": "kirocrew-worker",
            "agent_kind": "template",
            "seed": "Call work_brief first.",
        }
        _, dash = _call(
            "work_dispatch",
            args,
            {
                **_reads(),
                "POST /api/work-ledger/record": lambda req: {
                    "action": req.body["action"],
                    "item": {"item_id": "it_0000abcd"},
                },
                "POST /api/session-control/create": {"target": "chat-9-900", "title": "w"},
                "POST /api/session-control/send": {"target": "chat-9-900", "started": True},
            },
        )
        (create,) = dash.sent("POST /api/session-control/create")
        assert create.body["folder_id"] == "aaaaaaaaaaaa"


class TestSessionCreateFolderInCrewMode:
    """`session_create.folder` from a chat that turned Crew Mode on.

    The folder is never filed into and nothing is created; an EXISTING folder is
    still named so the worker gets its project directory. The reference resolves
    through the shared folder resolver, so an ambiguous, unknown or differently
    cased reference means what it means for every other folder tool.
    """

    _CREW_ROOT = {
        "key": "chat-1-100",
        "title": "Conductor",
        "crew_mode_root": True,
        "crew_mode_agent": "kirocrew",
    }

    def _routes(self, folders: list[dict] | None = None) -> dict[str, Any]:
        return {
            **_reads(folders=folders, slots=[dict(self._CREW_ROOT)]),
            "POST /api/session-control/create": lambda req: {
                "target": "chat-9-900",
                "title": "worker",
                "crew_mode": True,
                "folder_ignored": "crew_mode",
            },
        }

    def test_an_existing_folder_rides_as_the_id_only(self) -> None:
        out, dash = _call(
            "session_create", {"title": "worker", "folder": "kirocrew/0811"}, self._routes()
        )
        (create,) = _writes(dash)
        assert create.body["folder_id"] == "bbbbbbbbbbbb"
        assert "folder ignored" in out
        assert "filed in" not in out

    def test_an_ambiguous_reference_is_still_refused(self) -> None:
        # Ignoring it would pick a project directory nobody chose.
        folders = [
            {"id": "aaaaaaaaaaaa", "name": "kirocrew", "parent_id": None},
            {"id": "bbbbbbbbbbbb", "name": "0811", "parent_id": "aaaaaaaaaaaa"},
            {"id": "cccccccccccc", "name": "0811", "parent_id": "aaaaaaaaaaaa"},
        ]
        out, dash = _call(
            "session_create",
            {"title": "worker", "folder": "kirocrew/0811"},
            self._routes(folders=folders),
        )
        assert out.startswith("Error:")
        assert "render the same path" in out and "folder not found" not in out
        assert _writes(dash) == []

    def test_an_unknown_reference_is_ignored_like_the_folder_itself(self) -> None:
        """The conductor's instructions name a goal folder created on the way; a Crew
        Mode caller files nothing, so a reference that resolves to no existing folder
        names no project directory and the dispatch goes ahead unfiled."""
        out, dash = _call(
            "session_create", {"title": "worker", "folder": "kirocrew/missing"}, self._routes()
        )
        assert not out.startswith("Error:")
        (create,) = _writes(dash)
        assert create.path == "/api/session-control/create"
        assert "folder_id" not in create.body or not create.body["folder_id"]
        assert "folder ignored" in out


class TestAdvertisedSet:
    """Reaching this server means an agent spec referenced it.

    The assignment happened in that spec, so the process has nothing left to
    decide: it advertises its whole set.
    """

    def test_the_whole_set_is_advertised(self, monkeypatch) -> None:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        from kiro_crew.fabric_fields import FABRIC_TOOLS
        from kiro_crew.mcp_crew_list import NAME as CREW_LIST
        from kiro_crew.mcp_dashboard import _tool_definitions

        # Every tool the server's table defines is listed, with no caller filter;
        # ``crew_list`` follows the ``work_ledger.remote_dispatch`` switch and the
        # runtime fabric's tools (unset here, so off) the fabric's.
        defined = {t["name"] for t in _tool_definitions()}
        assert defined, "the dashboard MCP table defines no tool"
        advertised = {t["name"] for t in _list_tools()}
        assert sorted(defined - {CREW_LIST} - FABRIC_TOOLS - advertised) == []
        assert not FABRIC_TOOLS & advertised
        assert sorted(advertised - defined) == []
