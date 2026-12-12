"""A KAS bundle manifest's names, digests and versions are judged whole.

``_FILE_NAME_RE``, ``_SHA256_RE`` and ``_VERSION_RE`` end in ``$``, which also
matches just before a final newline, so every check of one uses ``fullmatch``: a
downloaded manifest whose value ends in a newline is refused at parse time.
"""

from __future__ import annotations

import copy

import pytest

from kiro_crew.acp import kas_bundle

NEWLINE = chr(10)


def _ref(file: str) -> dict:
    return {"file": file, "sha256": "a" * 64, "size": 1}


GOOD = {
    "version": "0.66.33",
    "package": "@kiro/agent",
    "platforms": {"linux-x64": _ref("kas-linux-x64.tar.xz")},
    "node": {"version": "22.11.0", "builds": {"linux-x64": _ref("node-linux-x64.tar.xz")}},
}


def _with(path: tuple, value: object) -> dict:
    data = copy.deepcopy(GOOD)
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return data


def test_the_well_formed_manifest_parses() -> None:
    assert kas_bundle.parse_manifest(GOOD).version == "0.66.33"


@pytest.mark.parametrize(
    "path, value",
    [
        (("version",), "0.66.33" + NEWLINE),
        (("node", "version"), "22.11.0" + NEWLINE),
        (("platforms", "linux-x64", "file"), "kas-linux-x64.tar.xz" + NEWLINE),
        (("platforms", "linux-x64", "sha256"), "a" * 64 + NEWLINE),
        (("node", "builds", "linux-x64", "file"), "node-linux-x64.tar.xz" + NEWLINE),
    ],
)
def test_a_manifest_value_with_a_trailing_newline_is_refused(path: tuple, value: str) -> None:
    with pytest.raises(kas_bundle.KasBundleError):
        kas_bundle.parse_manifest(_with(path, value))


def test_a_platform_key_with_a_trailing_newline_is_refused() -> None:
    data = copy.deepcopy(GOOD)
    data["platforms"] = {"linux-x64" + NEWLINE: _ref("kas-linux-x64.tar.xz")}
    with pytest.raises(kas_bundle.KasBundleError, match="bad platform key"):
        kas_bundle.parse_manifest(data)


def test_a_version_with_a_trailing_newline_names_no_manifest_url() -> None:
    assert kas_bundle.manifest_url_for("https://x.test/", "0.66.33").endswith(
        "/kas/0.66.33/manifest.json"
    )
    with pytest.raises(kas_bundle.KasBundleError, match="bad version"):
        kas_bundle.manifest_url_for("https://x.test/", "0.66.33" + NEWLINE)
