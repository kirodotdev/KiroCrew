"""The blob route reads an App Store art path exactly as ``app.json`` declares it.

``_merge_manifest`` rewrites each art path into a ``/api/apps/blob`` URL, and the route
reads ``path`` back with aiohttp, which decodes ``+`` as a space, splits at ``&``, cuts
at ``#`` and decodes ``%XX``. Written raw, ``assets/a&b.png`` reached the route as
``assets/a`` and ``icon.png&ref=other-branch`` set the route's ``ref``. The route's own
path check can only judge the name it is handed, so the URL must hand it the real one.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import registry


@pytest.mark.parametrize(
    "declared",
    [
        "assets/icon.png",
        "assets/a&b.png",
        "assets/a#b.png",
        "assets/%41.png",
        "assets/a+b.png",
        "assets/a b.png",
        "assets/icon.png&ref=other-branch",
    ],
)
def test_the_blob_route_reads_the_declared_art_path(declared: str) -> None:
    merged = registry._merge_manifest({"name": "demo", "repo": "o/demo"}, {"iconPath": declared})

    query = make_mocked_request("GET", merged["iconUrl"]).query

    assert query.getall("path") == [declared]
    assert query.getall("repo") == ["o/demo"]
    assert "ref" not in query


def test_an_art_path_that_is_not_valid_text_still_lists_the_row() -> None:
    merged = registry._merge_manifest(
        {"name": "demo", "repo": "o/demo"},
        {"iconPath": "assets/\ud800.png", "displayName": "Demo"},
    )

    assert merged["displayName"] == "Demo"
    assert merged["iconUrl"].startswith("/api/apps/blob?repo=o/demo&path=assets/")
