"""The calls this gateway makes about the secrets a Kiro Crew Server keeps for the person.

A chat on the server's runners starts with them in place
(``kirocrew_server.member_secrets``). Same transport and refusals as
:mod:`.client`, signed in with the person's member token. The server never
answers a value, and nothing here logs one.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from kiro_crew.connected_servers.client import API_PREFIX, _all_pages, _request
from kiro_crew.connected_servers.pool_client import _field, _refused_with_message

PATH = API_PREFIX + "/me/secrets"


def _one(secret_id: str) -> str:
    return PATH + "/" + quote(secret_id, safe="")


async def list_secrets(url: str, token: str) -> list[dict[str, Any]]:
    return await _all_pages(
        url + PATH + "?limit=500",
        token,
        "secrets",
        lambda status, payload: _refused_with_message(status, payload, "secrets"),
    )


async def create_secret(url: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    status, payload = await _request("POST", url + PATH, token=token, body=body)
    if status != 201:
        raise _refused_with_message(status, payload, "keep secret")
    return _field(payload, "secret", status, "keep secret")


async def update_secret(
    url: str, token: str, secret_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    status, payload = await _request("PATCH", url + _one(secret_id), token=token, body=body)
    if status != 200:
        raise _refused_with_message(status, payload, "change secret")
    return _field(payload, "secret", status, "change secret")


async def delete_secret(url: str, token: str, secret_id: str) -> None:
    status, payload = await _request("DELETE", url + _one(secret_id), token=token)
    if status != 204:
        raise _refused_with_message(status, payload, "remove secret")


__all__ = ["PATH", "create_secret", "delete_secret", "list_secrets", "update_secret"]
