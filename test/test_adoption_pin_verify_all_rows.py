"""``scripts/adoption_pin.py verify``: every row is checked and each failing one reported.

A row the tool refuses outright, a clone or download that fails, a measured row that
differs from the shipped one and a pin this release cannot adopt each fail their own
row, and the run goes on to the next, so one failing row hides none after it. The
single-row verdicts ``verify`` reaches are here too; what ``_measure`` refuses is
pinned in ``test_builtin_adoption_pins.py``, whose fixtures these tests share.
"""

from __future__ import annotations

import json
import subprocess
import urllib.error

import pytest
from builtin_adoption_helpers import NAME
from test_builtin_adoption_pins import _gone_copy_table, _parse, _pin_tool, _row, _work

import kiro_crew
from kiro_crew.apps.builtin_adoption_fetch import AdoptionRefused
from kiro_crew.apps.builtin_adoption_pins import load_adoption_pins


@pytest.fixture(autouse=True)
def _fresh_cache():
    load_adoption_pins.cache_clear()
    yield
    load_adoption_pins.cache_clear()


# One row: what verify reports for it


def test_the_pin_tool_verifies_a_pin_whose_wheel_copy_is_gone(monkeypatch, tmp_path, capsys):
    """The row is the one record left: the checks run with no wheel copy, as STAGE runs them."""
    tool = _pin_tool(monkeypatch)
    asked = []
    real_refusal = tool.pinned_tree_refusal

    def refusal(*args, **kwargs):
        asked.append(kwargs["shipped_manifest"])
        return real_refusal(*args, **kwargs)

    monkeypatch.setattr(tool, "pinned_tree_refusal", refusal)
    _table, row = _gone_copy_table(monkeypatch, tmp_path, tool)

    assert tool._verify() == 0, capsys.readouterr().err
    assert asked == [None]
    # ``compute`` measures a draft whose nav is a placeholder; the row's nav and its
    # frozen copy are carried.
    draft = _parse([_row(legacyNav={"route": "/x", "icon": "X"})])[NAME]
    measured = tool._measure(draft, _work(tmp_path))
    assert measured["legacyNav"] == row["legacyNav"]
    assert measured["deletedCopy"] == row["deletedCopy"]


def test_the_pin_tool_refuses_a_frozen_copy_that_is_not_the_deleted_one(
    monkeypatch, tmp_path, capsys
):
    """``verify`` re-derives the frozen copy from the commit that deleted the copy."""
    from builtin_adoption_helpers import repository_manifest

    tool = _pin_tool(monkeypatch)
    permissions = repository_manifest()["permissions"]
    wider = repository_manifest(permissions={**permissions, "api": [*permissions["api"], "/api/x"]})
    _gone_copy_table(monkeypatch, tmp_path, tool, frozen_from=wider)
    assert tool._verify() == 1
    assert "deletedCopy" in capsys.readouterr().err


def test_the_pin_tool_refuses_a_frozen_copy_beside_a_shipped_copy(monkeypatch, tmp_path, capsys):
    from builtin_adoption_helpers import repository_manifest

    tool = _pin_tool(monkeypatch)
    _gone_copy_table(monkeypatch, tmp_path, tool)
    tree = tmp_path / "tree"
    monkeypatch.setattr(tool, "_shipped", lambda _name: (tree, repository_manifest()))
    assert tool._verify() == 1
    assert "deletedCopy" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("tree_version", "min_version", "refused"),
    [
        ("0.15.0", "0.16.0", True),
        ("0.16.0", "0.16.0", False),
        ("0.16.0", "0.15.2", False),
        # A prerelease or build suffix counts as its release, as E3 counts it.
        ("0.15.0-rc.2", "0.16.0", True),
        ("0.15.0-rc.2", "0.15.0", False),
        ("0.16.0rc3", "0.16.0", False),
        ("0.16.0", "0.16.0-rc.1", False),
    ],
)
def test_the_pin_tool_refuses_a_gone_copy_pin_this_release_cannot_adopt(
    monkeypatch, tmp_path, capsys, tree_version, min_version, refused
):
    """E3 refuses it ``host_too_old`` and no copy is left to fall back on: the app is lost."""
    from builtin_adoption_helpers import repository_manifest

    from kiro_crew.apps.version import check_min_version

    tool = _pin_tool(monkeypatch)
    monkeypatch.setattr(kiro_crew, "__version__", tree_version)
    pinned = repository_manifest(minKiroCrewVersion=min_version)
    _gone_copy_table(monkeypatch, tmp_path, tool, pinned=pinned)

    assert (check_min_version(min_version) is not None) is refused
    assert tool._verify() == int(refused)
    message = (
        f"{NAME}: minKiroCrewVersion {min_version} is newer than this tree's version "
        f"{tree_version}; this release would refuse to adopt it (host_too_old)"
    )
    err = capsys.readouterr().err
    assert (message in err) is refused
    assert ("host_too_old" in err) is refused


def test_the_pin_tool_leaves_a_shipped_copy_to_serve_a_pin_too_new_for_it(
    monkeypatch, tmp_path, capsys
):
    """A row without a ``deletedCopy`` keeps its wheel copy, so E3 refusing the pin loses nothing."""
    from builtin_adoption_helpers import repository_manifest, shipped_manifest

    tool = _pin_tool(monkeypatch)
    monkeypatch.setattr(kiro_crew, "__version__", "0.15.0")
    pinned = repository_manifest(minKiroCrewVersion="0.16.0")
    _gone_copy_table(monkeypatch, tmp_path, tool, pinned=pinned)
    table = json.loads(tool._PINS_PATH.read_text(encoding="utf-8"))
    del table["pins"][0]["deletedCopy"]
    tool._PINS_PATH.write_text(json.dumps(table), encoding="utf-8")
    monkeypatch.setattr(tool, "_shipped", lambda _name: (tmp_path / "tree", shipped_manifest()))

    assert tool._verify() == 0, capsys.readouterr().err


# Every row: a failing row ends its own check, never the run

#: A frozen copy of the shape a row carries; only the shape is read at load.
_FROZEN_COPY = {"permissions": {}, "grants": {}}

_REFUSAL = (
    "alpha: minAppSdkLevel 21 is below App Kit seam level 22, which the pinned tree uses"
    " (kiro_crew.apps.backend_sdk.mkdirs_owner_only); compute it with --min-sdk-level 22"
    " or higher"
)


def _stubbed_table(monkeypatch, tmp_path, tool, outcomes, *, gone=(), pinned=None, extra=()):
    """Ship one fixture row per name in *outcomes*, each measured as its outcome says.

    An outcome is the exception ``_measure`` raises for that row, or the fields its
    measured row changes from the shipped one. A name in *gone* carries a frozen copy
    that the deletion's commit agrees with, *pinned* holds the pinned ``app.json``
    fields per name and *extra* rows are shipped as they are. ``_measure`` is stubbed:
    what it refuses is pinned row by row, and this is the loop around it. Returns the
    names in the order ``_measure`` was asked for them.
    """
    from builtin_adoption_helpers import repository_manifest

    rows = {
        name: _row(name=name, **({"deletedCopy": _FROZEN_COPY} if name in gone else {}))
        for name in outcomes
    }
    table = tmp_path / "adoption-pins.json"
    document = {"schemaVersion": 1, "pins": [*rows.values(), *extra]}
    table.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(tool, "_PINS_PATH", table)
    asked = []

    def fake_measure(pin, work):
        asked.append(pin.name)
        outcome = outcomes[pin.name]
        if isinstance(outcome, BaseException):
            raise outcome
        tree = work / tool._PINNED_TREE_DIR
        tree.mkdir()
        manifest = repository_manifest(name=pin.name, **(pinned or {}).get(pin.name, {}))
        (tree / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        return {**rows[pin.name], **outcome}

    monkeypatch.setattr(tool, "_measure", fake_measure)
    monkeypatch.setattr(tool, "_frozen_deleted_copy", lambda name: rows[name]["deletedCopy"])
    return asked


@pytest.mark.parametrize(
    ("failure", "line"),
    [
        pytest.param(SystemExit(_REFUSAL), _REFUSAL, id="refused"),
        pytest.param(
            subprocess.CalledProcessError(128, ["git", "fetch"]),
            "alpha: CalledProcessError: Command '['git', 'fetch']' returned non-zero exit"
            " status 128.",
            id="clone-failed",
        ),
        pytest.param(
            urllib.error.URLError("network unreachable"),
            "alpha: URLError: <urlopen error network unreachable>",
            id="download-failed",
        ),
        pytest.param(
            AdoptionRefused("tree_has_link", "ui/dist"),
            "alpha: AdoptionRefused: tree_has_link: ui/dist",
            id="archive-refused",
        ),
        pytest.param(
            ValueError("app.json must be a JSON object, got list"),
            "alpha: ValueError: app.json must be a JSON object, got list",
            id="manifest-unreadable",
        ),
    ],
)
def test_a_failing_row_leaves_every_row_after_it_checked(
    monkeypatch, tmp_path, capsys, failure, line
):
    """The first row fails, the middle one passes, the last differs: all three are reported."""
    tool = _pin_tool(monkeypatch)
    outcomes = {"alpha": failure, "middle": {}, "zulu": {"treeSha256": "d" * 64}}
    asked = _stubbed_table(monkeypatch, tmp_path, tool, outcomes)

    assert tool._verify() == 1
    captured = capsys.readouterr()
    assert asked == ["alpha", "middle", "zulu"]
    assert captured.out.splitlines() == ["middle: ok"]
    err = captured.err.splitlines()
    assert line in err
    assert any(entry.startswith("zulu: shipped ") and "d" * 64 in entry for entry in err)
    assert err[-1] == "2 of 3 rows failed: alpha, zulu"


def test_a_refused_row_and_a_pin_this_release_cannot_adopt_are_both_reported(
    monkeypatch, tmp_path, capsys
):
    tool = _pin_tool(monkeypatch)
    monkeypatch.setattr(kiro_crew, "__version__", "0.15.0")
    outcomes = {"alpha": SystemExit(_REFUSAL), "zulu": {}}
    pinned = {"zulu": {"minKiroCrewVersion": "0.16.0"}}
    _stubbed_table(monkeypatch, tmp_path, tool, outcomes, gone={"zulu"}, pinned=pinned)

    assert tool._verify() == 1
    err = capsys.readouterr().err.splitlines()
    assert _REFUSAL in err
    assert (
        "zulu: minKiroCrewVersion 0.16.0 is newer than this tree's version 0.15.0;"
        " this release would refuse to adopt it (host_too_old)"
    ) in err
    assert err[-1] == "2 of 2 rows failed: alpha, zulu"


def test_a_disclosure_that_differs_from_the_pinned_tree_fails_the_row(
    monkeypatch, tmp_path, capsys
):
    """The trust card shows the row's disclosure, so it must be the pinned tree's."""
    tool = _pin_tool(monkeypatch)
    shipped = {"permissions": {"api": ["/api/apps/alpha"]}}
    widened = {"permissions": {"api": ["/api/apps/alpha", "/api/apps/alpha/more"]}}
    outcomes = {"alpha": {"disclosure": widened}, "middle": {"disclosure": {}}, "zulu": {}}
    asked = _stubbed_table(monkeypatch, tmp_path, tool, outcomes)
    document = json.loads(tool._PINS_PATH.read_text(encoding="utf-8"))
    document["pins"][0]["disclosure"] = shipped
    document["pins"][1]["disclosure"] = {}
    tool._PINS_PATH.write_text(json.dumps(document), encoding="utf-8")

    assert tool._verify() == 1
    captured = capsys.readouterr()
    assert asked == ["alpha", "middle", "zulu"]
    # A row with no disclosure is still checked as before.
    assert captured.out.splitlines() == ["middle: ok", "zulu: ok"]
    err = captured.err.splitlines()
    assert any(e.startswith("alpha: shipped ") and "/api/apps/alpha/more" in e for e in err)
    assert err[-1] == "1 of 3 rows failed: alpha"


def test_a_row_that_does_not_validate_leaves_the_valid_rows_checked(monkeypatch, tmp_path, capsys):
    tool = _pin_tool(monkeypatch)
    asked = _stubbed_table(monkeypatch, tmp_path, tool, {"alpha": {}}, extra=[{"name": "zulu"}])

    assert tool._verify() == 1
    captured = capsys.readouterr()
    assert asked == ["alpha"]
    assert captured.out.splitlines() == ["alpha: ok"]
    assert "a row of the shipped pin file does not validate" in captured.err.splitlines()


@pytest.mark.parametrize(
    ("seam", "failure"),
    [
        ("_clone", subprocess.CalledProcessError(128, ["git", "fetch"])),
        ("_download", urllib.error.URLError("network unreachable")),
    ],
)
def test_a_failed_fetch_fails_its_row_instead_of_the_run(
    monkeypatch, tmp_path, capsys, seam, failure
):
    """Through the real ``_measure``: what the clone or the download raises is the row's failure."""
    tool = _pin_tool(monkeypatch)
    _gone_copy_table(monkeypatch, tmp_path, tool)

    def fail(*_args):
        raise failure

    monkeypatch.setattr(tool, seam, fail)
    assert tool._verify() == 1
    err = capsys.readouterr().err.splitlines()
    assert f"{NAME}: {type(failure).__name__}: {failure}" in err
    assert err[-1] == f"1 of 1 rows failed: {NAME}"


@pytest.mark.parametrize(
    "bad", [{}, "not a row", {"name": NAME}], ids=["nameless", "not-an-object", "same-name"]
)
def test_a_malformed_row_before_a_gone_copy_row_leaves_it_checked(
    monkeypatch, tmp_path, capsys, bad
):
    """Through the real ``_measure``: a gone copy's row is read from the rows that validate."""
    tool = _pin_tool(monkeypatch)
    table, _pin = _gone_copy_table(monkeypatch, tmp_path, tool)
    document = json.loads(table.read_text(encoding="utf-8"))
    document["pins"].insert(0, bad)
    table.write_text(json.dumps(document), encoding="utf-8")

    assert tool._verify() == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [f"{NAME}: ok"]
    assert "a row of the shipped pin file does not validate" in captured.err.splitlines()
