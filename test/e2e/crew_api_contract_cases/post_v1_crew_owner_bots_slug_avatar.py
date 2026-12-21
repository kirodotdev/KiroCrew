"""``POST /v1/crew/owner/bots/{slug}/avatar``: stage a picture for one Bot."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

#: A whole 1x1 PNG: the route refuses a body that stops before its IEND chunk.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000b49444154789c6360000200000500017a5eab3f0000000049454e44ae426082"
)


def _staged(body: Any) -> None:
    assert body["ok"] is True and body["staged"] is True, body


CASES = [
    Case(
        "the owner stages a picture",
        OWNER,
        200,
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        multipart={"file": ("face.png", PNG, "image/png")},
        check=_staged,
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        path={"slug": "no-such-bot"},
        multipart={"file": ("face.png", PNG, "image/png")},
    ),
]
