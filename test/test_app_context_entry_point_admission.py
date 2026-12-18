"""``ctx.entry_point_admission``: the fleet's plugin admission answer for an app's own group.

Seam level 26. A former built-in that lets companion packages plug into it seeded the
admission policy itself and evaluated each candidate by private name. What is pinned:
the answer is ``platform.admission``'s own evaluation of the policy
``load_admission_policy`` loads; nothing seeds the policy and nothing loads the entry
point; a fail-closed policy, an evaluation that raises, a non-``True`` answer, the
gateway's own platform group and an allowed answer that cannot be recorded are all not
admitted; and every answer leaves exactly one row under the app, the allowed one
written synchronously.
"""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import entry_point_admission_sdk
from kiro_crew.apps.context import AppContext
from kiro_crew.apps.entry_point_admission_sdk import EntryPointAdmission
from kiro_crew.platform import admission
from kiro_crew.platform.discovery import PLUGIN_GROUP

APP = "ops-probe"
GROUP = "kirocrew.ops_probe_providers"
OPERATION = f"{APP}.entry_point_admission"


def _ep(name: str = "companion", group: str = GROUP) -> importlib.metadata.EntryPoint:
    # A module that does not exist: loading this entry point would raise.
    return importlib.metadata.EntryPoint(
        name=name, value="no_such_module_xyz:register", group=group
    )


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every row the app's audit writer sends to the Security Event Log."""
    written: list[dict[str, Any]] = []
    sink = SimpleNamespace(log_api_access=lambda **row: written.append(row))
    monkeypatch.setattr("kiro_crew.apps.audit_sdk.sel", lambda: sink)
    return written


@pytest.fixture(autouse=True)
def _never_seed(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The seam is read-only: the policy is seeded by the gateway's first run, never here."""

    def _seed() -> bool:
        raise AssertionError("the admission answer must never seed the policy")

    _floor_monkeypatch.setattr(admission, "seed_default_policy", _seed)


def _policy(monkeypatch: pytest.MonkeyPatch, policy: Any) -> list[int]:
    loads: list[int] = []

    def _load() -> Any:
        loads.append(1)
        return policy

    monkeypatch.setattr(admission, "load_admission_policy", _load)
    return loads


def _ask(ep: Any) -> EntryPointAdmission:
    return AppContext(name=APP, data_dir=Path("unused")).entry_point_admission(ep)


def test_control_an_open_policy_admits_and_records_the_admission(monkeypatch, rows) -> None:
    loads = _policy(monkeypatch, admission.AdmissionPolicy.open_default())
    answer = _ask(_ep())

    assert answer == EntryPointAdmission(True, "admitted (open policy)")
    assert loads == [1]
    (row,) = rows
    assert (row["caller"], row["operation"], row["outcome"]) == (f"app:{APP}", OPERATION, "allowed")
    assert row["resources"] == f"group={GROUP} entry_point=companion"
    # Written synchronously: an admission nobody can reconstruct is refused.
    assert row["critical"] is True


def test_the_fail_closed_policy_of_a_missing_file_admits_nothing(monkeypatch, rows) -> None:
    _policy(monkeypatch, admission._fail_closed_policy())
    answer = _ask(_ep())

    assert answer.admitted is False
    (row,) = rows
    assert (row["operation"], row["outcome"]) == (OPERATION, "denied")
    assert row["error"] == answer.reason


def test_a_banned_package_is_refused_with_the_policys_own_wording(monkeypatch, rows) -> None:
    _policy(monkeypatch, admission.AdmissionPolicy(banned=["companion"]))
    answer = _ask(_ep())

    assert answer.admitted is False and "banned" in answer.reason
    assert [row["outcome"] for row in rows] == ["denied"]


def test_an_evaluation_that_raises_is_not_an_admission(monkeypatch, rows) -> None:
    _policy(monkeypatch, admission.AdmissionPolicy.open_default())

    def _broken(ep: Any, policy: Any) -> Any:
        raise RuntimeError("the manifest could not be read")

    monkeypatch.setattr(admission, "evaluate_admission", _broken)
    answer = _ask(_ep())

    assert answer == EntryPointAdmission(False, "the admission check could not be evaluated")
    assert [row["outcome"] for row in rows] == ["denied"]


def test_only_a_plain_true_from_the_policy_is_an_admission(monkeypatch, rows) -> None:
    _policy(monkeypatch, admission.AdmissionPolicy.open_default())
    monkeypatch.setattr(
        admission,
        "evaluate_admission",
        lambda ep, policy: SimpleNamespace(allowed="yes", reason="truthy, not True"),
    )
    assert _ask(_ep()).admitted is False
    assert [row["outcome"] for row in rows] == ["denied"]


def test_the_gateways_own_platform_group_is_never_answered(monkeypatch, rows) -> None:
    loads = _policy(monkeypatch, admission.AdmissionPolicy.open_default())
    answer = _ask(_ep(group=PLUGIN_GROUP))

    assert answer.admitted is False and "admitted at boot" in answer.reason
    assert loads == []
    (row,) = rows
    assert row["outcome"] == "denied"
    assert row["resources"] == f"group={PLUGIN_GROUP} entry_point=companion"


def test_an_admission_that_cannot_be_recorded_is_refused(monkeypatch) -> None:
    _policy(monkeypatch, admission.AdmissionPolicy.open_default())
    written: list[dict[str, Any]] = []

    def _log(**row: Any) -> None:
        if row.get("critical"):
            raise OSError("the security event log is not writable")
        written.append(row)

    monkeypatch.setattr(
        "kiro_crew.apps.audit_sdk.sel", lambda: SimpleNamespace(log_api_access=_log)
    )
    answer = _ask(_ep())

    assert answer == EntryPointAdmission(False, "the admission decision could not be recorded")
    assert [row["outcome"] for row in written] == ["denied"]


@pytest.mark.parametrize("not_an_entry_point", [None, "companion", {"group": GROUP}, 3])
def test_anything_but_an_entry_point_is_refused_before_anything_is_read(
    monkeypatch, rows, not_an_entry_point: Any
) -> None:
    loads = _policy(monkeypatch, admission.AdmissionPolicy.open_default())
    with pytest.raises(TypeError):
        _ask(not_an_entry_point)
    assert loads == [] and rows == []


def test_the_answer_is_for_the_contexts_own_name(monkeypatch) -> None:
    asked: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        entry_point_admission_sdk,
        "entry_point_admission",
        lambda app, ep: asked.append((app, ep)) or EntryPointAdmission(False, "probe"),
    )
    ep = _ep()
    _ask(ep)
    assert asked == [(APP, ep)]
