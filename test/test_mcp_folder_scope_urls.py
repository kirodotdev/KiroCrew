"""A shared backend's folder scoping leaves a URL or file-URI argument as it is."""

from __future__ import annotations

import os

import pytest

from kiro_crew.mcp_gateway import folder_scope

FOLDER = os.path.join(os.sep, "work", "chat1")

URL_VALUES = [
    "https://example.com/a.txt",
    "file:///srv/data/a.txt",
    "s3://bucket/key",
]

SOURCE_TOOL = {
    "name": "fetch_into",
    "inputSchema": {
        "type": "object",
        "properties": {"source": {"type": "string"}, "destination": {"type": "string"}},
    },
}
URI_PATH_TOOL = {
    "name": "open",
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string", "format": "uri"}},
    },
}


@pytest.mark.parametrize("folder_user", [True, False])
@pytest.mark.parametrize("value", URL_VALUES)
def test_a_url_or_file_uri_argument_is_not_joined_onto_the_folder(
    value: str, folder_user: bool
) -> None:
    for tool, key in (
        (SOURCE_TOOL, "source"),
        (SOURCE_TOOL, "destination"),
        (URI_PATH_TOOL, "path"),
    ):
        scope = folder_scope.scan_tool(tool)
        assert scope.confinable is True
        out = folder_scope.scope_arguments({key: value}, scope, FOLDER, folder_user=folder_user)
        assert out == {key: value}


def test_a_url_inside_a_path_list_stays_while_its_neighbours_are_scoped() -> None:
    tool = {
        "name": "read_many",
        "inputSchema": {
            "type": "object",
            "properties": {"paths": {"type": "array", "items": {"type": "string"}}},
        },
    }
    scope = folder_scope.scan_tool(tool)
    out = folder_scope.scope_arguments(
        {"paths": ["a.txt", "https://example.com/a.txt"]}, scope, FOLDER, folder_user=True
    )
    assert out == {"paths": [os.path.join(FOLDER, "a.txt"), "https://example.com/a.txt"]}


def test_a_relative_file_name_is_still_joined_onto_the_folder() -> None:
    scope = folder_scope.scan_tool(SOURCE_TOOL)
    out = folder_scope.scope_arguments({"source": "notes/a.txt"}, scope, FOLDER, folder_user=True)
    assert out == {"source": os.path.join(FOLDER, "notes", "a.txt")}
