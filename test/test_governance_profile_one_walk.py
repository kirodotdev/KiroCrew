"""One governance question walks the profiles directory once, and never caches past it.

The static ``allowedTools`` writers ask ``may_skip_gate_now`` once per ref, and the
gate asks the same profile predicates per call. Each answer reads the profiles
directory's fingerprint (a listing plus a stat per profile), so a second walk inside
one answer doubles that cost and adds no freshness. Nothing may be kept between two
answers: a profile added, edited or removed between them governs the second.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.platform import governance as gov
from kiro_crew.platform import governance_profiles as gp

_DENY_DELETE = {"mode": "deny", "deny": ["@ops/delete"]}


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    for i in range(3):
        _write(d, f"p{i}", {"mode": "deny", "deny": [f"@other{i}/x"]})
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


@pytest.fixture
def walks(monkeypatch, profiles_dir):
    real = gp._dir_fingerprint
    count = {"n": 0}

    def _counting(directory):
        count["n"] += 1
        return real(directory)

    monkeypatch.setattr(gp, "_dir_fingerprint", _counting)
    assert gp._store().resolved() is True  # prime, so the walks below are warm reads
    count["n"] = 0
    return count


def _write(d: Path, name: str, mcp: dict) -> None:
    body = {"name": name, "bind": {"type": "surface", "id": name}, "mcp": mcp}
    (d / f"{name}.json").write_text(json.dumps(body))


@pytest.mark.parametrize(
    "ask",
    [
        lambda: gp.any_configured_profile_governs("@ops/delete"),
        lambda: gp.any_configured_profile_has_say("@ops/delete"),
        lambda: gp.any_configured_profile_constrains("mcp"),
        lambda: gov.may_skip_gate_now("@ops/delete"),
    ],
    ids=["governs", "has_say", "constrains", "may_skip_gate_now"],
)
def test_one_answer_walks_the_profiles_directory_once(walks, ask) -> None:
    ask()
    assert walks["n"] == 1


def test_a_profile_added_between_two_answers_governs_the_second(walks, profiles_dir) -> None:
    assert gov.may_skip_gate_now("@ops/delete") is True
    _write(profiles_dir, "late", _DENY_DELETE)
    assert gov.may_skip_gate_now("@ops/delete") is False
    assert walks["n"] == 2


def test_a_profile_edited_between_two_answers_governs_the_second(walks, profiles_dir) -> None:
    assert gov.may_skip_gate_now("@ops/delete") is True
    _write(profiles_dir, "p0", _DENY_DELETE)
    assert gov.may_skip_gate_now("@ops/delete") is False


def test_a_profile_removed_between_two_answers_stops_governing_the_second(
    walks, profiles_dir
) -> None:
    _write(profiles_dir, "late", _DENY_DELETE)
    assert gov.may_skip_gate_now("@ops/delete") is False
    (profiles_dir / "late.json").unlink()
    assert gov.may_skip_gate_now("@ops/delete") is True
