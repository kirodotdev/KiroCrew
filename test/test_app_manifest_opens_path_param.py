"""``ui.pages[].opensPathParam``: the query parameter a page reads a file path from.

Seam level 21. The dashboard's "Open in <app>" builds ``<route>?<param>=<path>`` from
it, so the manifest refuses a name the link would have to encode, and the field
reaches the ``/api/apps`` listing through the page's own serialization.
"""

from __future__ import annotations

import pytest
from app_manifest_helpers import _valid_manifest

from kiro_crew.apps.manifest import AppManifest


def _manifest(**page: str) -> AppManifest:
    return AppManifest.from_dict(
        _valid_manifest(
            ui={"entry": "dist/index.mjs", "pages": [{"route": "/x", "label": "X", **page}]}
        )
    )


def _param_errors(manifest: AppManifest) -> list[str]:
    return [e for e in manifest.validate() if "opensPathParam" in e]


def test_it_round_trips_and_is_left_out_when_unset() -> None:
    page = _manifest(opensPathParam="path").ui.pages[0]
    assert page.opensPathParam == "path"
    assert page.to_dict()["opensPathParam"] == "path"
    assert _manifest().ui.to_dict()["pages"][0] == {"route": "/x", "label": "X"}


@pytest.mark.parametrize("param", ["path", "file_path", "p-2", "A" * 64])
def test_a_plain_name_validates(param: str) -> None:
    assert _param_errors(_manifest(opensPathParam=param)) == []


@pytest.mark.parametrize("param", ["a b", "p&x", "path=", "a/b", "#x", "ü", "A" * 65])
def test_a_name_the_link_would_have_to_encode_is_refused(param: str) -> None:
    errors = _param_errors(_manifest(opensPathParam=param))
    assert len(errors) == 1 and repr(param) in errors[0]


def test_an_unset_param_is_no_error() -> None:
    assert _param_errors(_manifest()) == []
