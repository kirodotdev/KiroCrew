"""``DELETE /v1/files/{file_id}``: each caller deletes only the files it uploaded."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _deleted(body: Any) -> None:
    assert body["deleted"] is True and body["object"] == "file.deleted", body
    assert body["id"].startswith("file_"), body


CASES = [
    Case(
        "the owner deletes a file the owner uploaded",
        OWNER,
        200,
        path=lambda gateway: {"file_id": gateway.owner_file()},
        check=_deleted,
    ),
    Case(
        "an id no file has is not found",
        OWNER,
        404,
        "not_found",
        path={"file_id": "file_ffffffffffffffffffffffff"},
    ),
    Case(
        "an app cannot delete the owner's file",
        APP,
        404,
        "not_found",
        path=lambda gateway: {"file_id": gateway.owner_file()},
    ),
]
