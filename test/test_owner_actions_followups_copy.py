"""Owner action cards: what the owner reads before a yes (#58639 follow-ups)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from kiro_crew import change_card_owner_action as card_kind
from kiro_crew import change_card_owner_action_grant as grant_kind
from kiro_crew.owner_actions import request_kinds


def test_the_attach_headline_and_line_say_what_a_pod_is() -> None:
    facts = {"destination": "b@box", "user": "builder", "host_key_checked": True}
    title = request_kinds.attach_title(facts, "Fleet")
    line = request_kinds.REQUEST_KINDS["host.attach"].line(facts, "Fleet")
    assert title.startswith("Let Fleet ") and "a pod, a copy of Kiro Crew" in title
    assert "A pod is a copy of Kiro Crew" in line
    other = {**facts, "for_app": "other", "for_label": "Other"}
    assert "does Other's work" in request_kinds.attach_title(other, "Fleet")


def test_a_key_card_names_the_machines_that_get_the_key(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import pod_sign_in

    def job(name: str, acknowledged: bool) -> Any:
        return SimpleNamespace(
            label=name,
            profile=f"u@{name}",
            removed_at=None,
            launched_by="fleet-app",
            attach={"destination": name, "key_acknowledged": acknowledged},
        )

    async def jobs(state: Any) -> list[Any]:
        return [job("lab-b", True), job("lab-a", True), job("lab-c", False)]

    monkeypatch.setattr("kiro_crew.owner_actions.kinds_hosts.launch_jobs", jobs)
    monkeypatch.setattr("kiro_crew.cloud.attach_engine.is_attached", lambda j: True)
    monkeypatch.setattr(pod_sign_in, "state", lambda: {"has_key": False, "mode": "host"})
    spec = request_kinds.REQUEST_KINDS["pod_sign_in.set_key"]
    facts = asyncio.run(spec.resolve(None, {}, "fleet-app"))
    assert facts["key_machines"] == ["lab-a", "lab-b"]
    out: dict[str, Any] = {}
    card_kind.build_preview(
        {
            "request_id": "0123456789ab",
            "kind": "pod_sign_in.set_key",
            "app": "fleet-app",
            "app_label": "Fleet",
            "tool": "t",
            "args": {},
            "facts": facts,
        },
        {},
        out,
    )
    row = {"label": "Machines that get a copy of the key", "after": "lab-a, lab-b"}
    assert row in out["changes"]
    mode = request_kinds.REQUEST_KINDS["pod_sign_in.set_mode"]
    asked = asyncio.run(mode.resolve(None, {"mode": "api_key"}, "fleet-app"))
    assert "lab-a, lab-b" in mode.line(asked, "Fleet")
    assert "key_machines" not in asyncio.run(mode.resolve(None, {"mode": "host"}, "fleet-app"))


def test_a_grant_card_lists_the_attached_machines_its_glob_matches(monkeypatch) -> None:
    def job(host: str, app: str) -> Any:
        return SimpleNamespace(
            label="", profile=f"u@{host}", removed_at=None, launched_by=app, attach={"x": 1}
        )

    jobs = [job("a.lab", "fleet-app"), job("b.lab", "other"), job("c.prod", "fleet-app")]
    monkeypatch.setattr(
        "kiro_crew.cloud.launch_job.LaunchJobStore", lambda: SimpleNamespace(list=lambda: jobs)
    )
    monkeypatch.setattr("kiro_crew.cloud.attach_engine.is_attached", lambda j: True)
    attach = {"app": "fleet-app", "kind": "host.attach", "scope": {"destination": "*.lab"}}
    assert grant_kind._matching_machines(attach) == ["u@a.lab", "u@b.lab"]
    detach = {**attach, "kind": "host.detach"}
    assert grant_kind._matching_machines(detach) == ["u@a.lab"]
    out: dict[str, Any] = {}
    snap = {"installed": True, "label": "Fleet", "machines": ["u@a.lab"]}
    grant_kind.build_grant_preview({**attach, "days": 30}, snap, out)
    assert {"label": "Attached machines that match now", "after": "u@a.lab"} in out["changes"]
    assert (
        grant_kind._matching_machines(
            {"app": "fleet-app", "kind": "pod_sign_in.set_mode", "scope": {"modes": ["host"]}}
        )
        is None
    )
