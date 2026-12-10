"""A folder whose NAME is twelve hex characters (``123456789012``) is found by its path.

Only a reference matching no folder id and no folder path fails, and is never created.
"""

from __future__ import annotations

from mcp_dashboard_folders_helpers import (
    _CALLER,
    _call,
    _minting_post,
    _slots_with_caller,
    _writes,
)

from kiro_crew.mcp_dashboard import TABLE, _resolve_chat_folder_id
from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
from kiro_crew.mcp_tools.table import ToolContext

ACCOUNT = "123456789012"  # a 12-digit AWS account id: 12 chars of [0-9a-f]


class _Gateway:
    """One folder list the create route appends to and every GET reads back."""

    def __init__(self) -> None:
        self.folders: list[dict] = [{"id": "aaaaaaaaaaaa", "name": "Accounts", "parent_id": ""}]
        self.slots = _slots_with_caller({"key": "chat-2-200", "title": "Audit", "folder_id": ""})
        mint = _minting_post()

        def _post(req):
            row = mint(req)
            self.folders.append(row)
            return row

        self.dash = InMemoryDashboardClient(
            {
                "GET /api/chat/folders": lambda _req: list(self.folders),
                "GET /api/chat/slots": lambda _req: list(self.slots),
                "POST /api/chat/folders": _post,
                "PATCH /api/chat/slots/{key}/folder": {"ok": True},
            }
        )

    def call(self, name: str, args: dict) -> str:
        return TABLE.call(name, args, ToolContext(self.dash, _CALLER))


def test_a_folder_the_tool_created_by_an_id_shaped_name_is_found_by_that_name() -> None:
    gw = _Gateway()
    made = gw.call("chat_folder_create", {"name": ACCOUNT})
    assert made.startswith("Created folder"), made
    new_id = gw.folders[-1]["id"]
    tree = gw.call("chat_folder_tree", {})
    assert f"{new_id}  {ACCOUNT}" in tree  # listed under the path it was given

    moved = gw.call("chat_folder_move_session", {"session": "chat-2-200", "folder": ACCOUNT})
    patches = [w for w in _writes(gw.dash) if w.method == "PATCH"]
    # One filing write, into the folder the tree lists under that path.
    assert len(patches) == 1, moved
    assert patches[0].body == {"folder_id": new_id}
    assert moved.startswith("Moved session"), moved

    sub = gw.call("chat_folder_create", {"name": "billing", "parent": ACCOUNT})
    posts = [w for w in _writes(gw.dash) if w.method == "POST"]
    assert len(posts) == 2, sub  # the account folder, then billing inside it
    assert posts[1].body == {"name": "billing", "parent_id": new_id}


def test_the_read_only_resolver_finds_an_existing_id_shaped_name() -> None:
    folders = [{"id": "f00000000001", "name": ACCOUNT, "parent_id": ""}]
    assert _resolve_chat_folder_id(ACCOUNT, folders) == ("f00000000001", None)


def test_an_id_shaped_reference_that_names_nothing_is_still_not_created() -> None:
    out, dash = _call("chat_folder_create", {"name": "x", "parent": "0123456789ab"})
    assert out.startswith("Error:") and "folder not found" in out
    assert _writes(dash) == []
