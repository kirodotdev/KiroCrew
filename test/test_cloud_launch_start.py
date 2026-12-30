"""The launch's locked sequence moved to ``cloud_launch_start``; its shape is pinned here.

``POST /api/cloud/launch`` (``handlers_cloud.api_cloud_launch_create``) parses the body and
hands the launch to ``cloud_launch_start.start_launch``, which the app hosts seam runs too.
Asserted on the code as a tree: a behavioural test of the first would need a slow disk.
"""

from __future__ import annotations

from kiro_crew.dashboard import handlers_cloud as hc


def test_the_engine_is_resolved_off_the_event_loop() -> None:
    """Resolving an engine reads ``cloud.json``, so it must not run on the loop.

    A slow disk would stall the gateway's other requests and heartbeat. Asserted on the
    code, as a TREE: a behavioural test would need a slow disk, and a substring would
    pin line breaks.
    """
    import ast
    import inspect
    import textwrap

    from kiro_crew.dashboard import cloud_launch_start

    # The launch's locked sequence lives in ``cloud_launch_start._start_launch``, which
    # reaches the handler module's helpers as ``hc._in_executor``.
    tree = ast.parse(textwrap.dedent(inspect.getsource(cloud_launch_start._start_launch)))
    wrapped = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and ast.unparse(n.func).split(".")[-1] == "_in_executor"
        and "_engine" in ast.unparse(n)
    ]
    assert wrapped, "the engine resolve is not inside an _in_executor call"


def test_the_confirmed_recipient_is_read_from_the_body_unaltered() -> None:
    """The operator's confirmation reaches the seam as they gave it.

    It is the one input here that does NOT come from ``cloud.json``, which is the whole
    reason it can contradict it. So this handler neither validates nor normalises it: a
    check here would be a second copy of the engine's rule, and the two drifting is how a
    value passes one and fails the other. It reads the field and forwards it.
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(hc.api_cloud_launch_create)))
    reads = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n).startswith("body.get('confirm_recipient'")
    ]
    assert reads, "the launch body's confirm_recipient is never read"
    from kiro_crew.dashboard import cloud_launch_start

    handed_on = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and ast.unparse(n.func) == "start_launch"
        and "confirm_recipient=confirm_recipient" in ast.unparse(n)
    ]
    assert handed_on, "the confirmation is read and then not handed to the launch"
    start = ast.parse(textwrap.dedent(inspect.getsource(cloud_launch_start._start_launch)))
    forwarded = [
        n
        for n in ast.walk(start)
        if isinstance(n, ast.Call)
        and "_engine" in ast.unparse(n)
        and "confirm_recipient" in ast.unparse(n)
    ]
    assert forwarded, "the confirmation is read and then not passed to the engine"


class _RecordingEngine:
    """A lane engine with its own teardown that records what it was asked to remove."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def teardown(self, *, tag: str, profile: str, region: str, ec2_id: str = "") -> bool:
        self.calls.append({"tag": tag, "profile": profile, "region": region, "ec2_id": ec2_id})
        return True


def _lane_job(tmp_path):
    from kiro_crew.cloud import launch_job as lj

    store = lj.LaunchJobStore(root=tmp_path / "jobs")
    job = store.create(provider_id="aws_lightsail", profile="p", region="us-east-2", size_key="x")
    job.tag = "kc-a1b2c3"
    job.lane_state = {"ec2_id": "i-0abc12345"}
    store.save(job)
    return store.get(job.id)


def test_a_delete_with_no_place_tears_down_the_jobs_own(tmp_path) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.cloud_launch_start import destroy_crew

    job = _lane_job(tmp_path)
    engine = _RecordingEngine()
    state = SimpleNamespace(cloud_launch_engine=engine)
    out = destroy_crew(state, [job], job.tag, "", "", "aws_lightsail")
    assert out["ok"]
    assert engine.calls == [
        {"tag": job.tag, "profile": "p", "region": "us-east-2", "ec2_id": "i-0abc12345"}
    ]


def test_a_delete_naming_another_place_deletes_nothing(tmp_path) -> None:
    from types import SimpleNamespace

    import pytest

    from kiro_crew.dashboard.cloud_launch_start import destroy_crew
    from kiro_crew.validation import ValidationError

    job = _lane_job(tmp_path)
    engine = _RecordingEngine()
    state = SimpleNamespace(cloud_launch_engine=engine)
    with pytest.raises(ValidationError):
        destroy_crew(state, [job], job.tag, "p", "eu-west-1", "aws_lightsail")
    assert engine.calls == []


def test_a_delete_with_no_place_records_the_app_hosts_removal(tmp_path, monkeypatch) -> None:
    """The owner's delete of an app's host with no profile or region in the request marks
    that host's job, so the app's slot is freed by the app's own removal path."""
    import asyncio

    from test_cloud_handlers import _req, _state

    from kiro_crew.cloud import launch_job as lj

    monkeypatch.setattr(hc.sys, "platform", "linux")
    lane = type("P", (), {"id": "aws_lightsail", "kind": "aws_lightsail", "posix_only": False})()
    monkeypatch.setattr(hc, "_provisioners", lambda: [lane])
    state = _state(tmp_path)
    state.cloud_launch_engine = _RecordingEngine()
    store = state.cloud_launch_store
    job = store.create(
        provider_id="aws_lightsail",
        profile="p",
        region="us-east-2",
        size_key="x",
        launched_by="example",
    )
    job.tag = "kc-a1b2c3"
    store.save(job)
    recorded: list[str] = []
    monkeypatch.setattr(
        lj.LaunchJobStore, "keep_removal_request", lambda self, jid, at: recorded.append(jid)
    )
    req = _req("DELETE", f"/api/cloud/{job.tag}", state=state, match_info={"tag": job.tag})
    resp = asyncio.run(hc.api_cloud_destroy(req))
    assert resp.status == 200, resp.body
    assert state.cloud_launch_engine.calls[0]["region"] == "us-east-2"
    assert recorded == [job.id]
