"""A launch that did not start: its kept log, its closable card and its record.

``failure_log`` on the job is the machine's last output, scrubbed; a failed
launch that left nothing can be deleted when its card is closed, and the next
launch drops such records. No cloud: the engine is a fake.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.cloud import launch_failure_log as lfl
from kiro_crew.cloud import launch_job as lj
from kiro_crew.dashboard import handlers_cloud_launch_close as close_route


class _Handle:
    already_logged_in = True
    url = ""
    code = ""
    ports: list = []

    def wait(self, cancel: threading.Event) -> bool:
        return True

    def close(self) -> None:
        pass


class _Stopped(RuntimeError):
    def __init__(self, message: str, failure_log: str) -> None:
        super().__init__(message)
        self.failure_log = failure_log


class _Engine:
    def __init__(self, provision_exc=None, teardown_confirms=True):
        self.provision_exc = provision_exc
        self.teardown_confirms = teardown_confirms

    def preflight(self, profile, region):
        pass

    def provision(self, *, tag, size_key, profile, region):
        if self.provision_exc:
            raise self.provision_exc
        return "i-0abc123456789def0"

    def begin_signin(self, *, instance_id, profile, region):
        return _Handle()

    def register(self, *, instance_id, tag, profile, region):
        pass

    def teardown(self, *, tag, profile, region):
        return self.teardown_confirms


def _store(tmp_path):
    return lj.LaunchJobStore(root=tmp_path / "launch-jobs")


def _failed(tmp_path, store, *, log="", teardown_confirms=True):
    job = store.create(profile="dev", region="us-east-1", size_key="balanced")
    exc = _Stopped("the machine did not start", log)
    return lj.run_launch(job, store, _Engine(exc, teardown_confirms))


class TestFailureLogText:
    def test_credentials_and_home_user_names_are_scrubbed(self):
        raw = (
            "fetch https://bob:hunter2pass@example.com/pkg\n"
            "Authorization: Bearer abcDEF123456789xyz\n"
            "cd /home/alice/proj && ls /Users/alice/x /local/home/alice/y C:\\Users\\alice\\z\n"
        )
        out = lfl.failure_log_text(raw)
        assert "hunter2pass" not in out and "abcDEF123456789xyz" not in out
        assert "alice" not in out
        assert "~/proj" in out and "~/x" in out and "~/y" in out

    def test_a_windows_path_written_with_forward_slashes_loses_its_user_name(self):
        assert lfl.failure_log_text("C:/Users/alice/app") == "~/app"

    def test_a_windows_user_name_with_a_space_goes_whole(self):
        assert lfl.failure_log_text("C:\\Users\\Alice Smith\\app") == "~\\app"

    def test_only_the_last_lines_are_kept_and_long_lines_are_marked(self):
        raw = "\n".join(f"line {i}" for i in range(100)) + "\n" + "x" * 900
        lines = lfl.failure_log_text(raw).splitlines()
        assert len(lines) == lfl.FAILURE_LOG_LINES
        assert lines[0] == "line 41"
        assert lines[-1].endswith(" [truncated]")
        assert len(lines[-1]) == lfl.FAILURE_LOG_LINE_CHARS

    @pytest.mark.parametrize("raw", [None, 7, "", "  \n "])
    def test_no_text_is_no_log(self, raw):
        assert lfl.failure_log_text(raw) == ""


class TestRunLaunch:
    def test_a_launch_that_did_not_start_keeps_its_scrubbed_log(self, tmp_path):
        s = _store(tmp_path)
        out = _failed(tmp_path, s, log="NOT_READY gateway not answering\nlog in /home/alice")
        saved = s.get(out.id)
        assert saved.failure_log == "NOT_READY gateway not answering\nlog in ~"
        assert saved.to_dict()["failure_log"] == saved.failure_log

    def test_the_error_line_on_the_card_loses_the_home_user_name_too(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        out = lj.run_launch(job, s, _Engine(_Stopped("cannot read /home/alice/x", "")))
        assert "alice" not in out.error
        assert "alice" not in out.step(lj.STEP_PROVISION).detail

    def test_only_a_failed_provision_keeps_a_log(self, tmp_path):
        class _RegisterFails(_Engine):
            def register(self, *, instance_id, tag, profile, region):
                raise _Stopped("register failed", "a later step's output")

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        assert lj.run_launch(job, s, _RegisterFails()).failure_log == ""

    def test_a_confirmed_rollback_left_nothing(self, tmp_path):
        s = _store(tmp_path)
        out = s.get(_failed(tmp_path, s).id)
        assert out.rolled_back is True
        assert out.left_nothing is True
        assert out.to_dict()["left_nothing"] is True

    def test_an_unconfirmed_rollback_did_not_leave_nothing(self, tmp_path):
        s = _store(tmp_path)
        out = s.get(_failed(tmp_path, s, teardown_confirms=False).id)
        assert out.rolled_back is False
        assert out.left_nothing is False

    def test_a_record_without_its_steps_is_not_left_nothing(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.FAILED
        job.steps = [st for st in job.steps if st.key != lj.STEP_CONNECT]
        assert job.left_nothing is False

    def test_a_registered_crew_is_never_left_nothing(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.FAILED
        job.rolled_back = True
        job.step(lj.STEP_CONNECT).state = lj.STEP_DONE
        assert job.left_nothing is False
        job.step(lj.STEP_CONNECT).state = lj.STEP_PENDING
        job.instance_id = "i-0abc123456789def0"
        assert job.left_nothing is False


class TestNextLaunchClears:
    def test_a_new_launch_drops_earlier_records_that_left_nothing(self, tmp_path):
        s = _store(tmp_path)
        gone = _failed(tmp_path, s)
        kept = _failed(tmp_path, s, teardown_confirms=False)
        new = s.create(profile="dev", region="us-east-1", size_key="balanced")
        ids = {j.id for j in s.list()}
        assert gone.id not in ids
        assert {kept.id, new.id} <= ids

    def test_another_lane_s_records_are_left_alone(self, tmp_path):
        s = _store(tmp_path)
        other = _failed(tmp_path, s)
        other.provider_id = "other_lane"
        s.save(other)
        s.create(profile="dev", region="us-east-1", size_key="balanced")
        assert s.get(other.id) is not None

    def test_a_record_that_cannot_be_removed_does_not_stop_the_launch(self, tmp_path, monkeypatch):
        s = _store(tmp_path)
        _failed(tmp_path, s)

        def refuse(job_id):
            raise PermissionError("read-only")

        monkeypatch.setattr(s, "delete", refuse)
        new = s.create(profile="dev", region="us-east-1", size_key="balanced")
        assert s.get(new.id) is not None


def _state(tmp_path):
    return SimpleNamespace(owner_id="owner-1", cloud_launch_store=_store(tmp_path))


def _req(state, job_id):
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("DELETE", "/x", app=app, match_info={"id": job_id})
    req["user"] = "owner-1"
    req["app"] = ""
    return req


class TestDeleteRoute:
    @pytest.mark.asyncio
    async def test_closing_a_launch_that_left_nothing_deletes_it(self, tmp_path):
        state = _state(tmp_path)
        out = _failed(tmp_path, state.cloud_launch_store)
        resp = await close_route.api_cloud_launch_delete(_req(state, out.id))
        assert resp.status == 200
        assert json.loads(resp.body.decode("utf-8")) == {"deleted": out.id}
        assert state.cloud_launch_store.get(out.id) is None

    @pytest.mark.asyncio
    async def test_a_record_that_may_name_a_machine_is_kept(self, tmp_path):
        state = _state(tmp_path)
        out = _failed(tmp_path, state.cloud_launch_store, teardown_confirms=False)
        resp = await close_route.api_cloud_launch_delete(_req(state, out.id))
        assert resp.status == 409
        assert json.loads(resp.body.decode("utf-8"))["code"] == "launch_job_kept"
        assert state.cloud_launch_store.get(out.id) is not None

    @pytest.mark.asyncio
    async def test_a_record_removed_meanwhile_is_not_found(self, tmp_path, monkeypatch):
        state = _state(tmp_path)
        out = _failed(tmp_path, state.cloud_launch_store)
        monkeypatch.setattr(state.cloud_launch_store, "delete", lambda job_id: False)
        resp = await close_route.api_cloud_launch_delete(_req(state, out.id))
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_an_unknown_job_is_not_found(self, tmp_path):
        state = _state(tmp_path)
        resp = await close_route.api_cloud_launch_delete(_req(state, "0" * 32))
        assert resp.status == 404


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        (
            "User: arn:aws:iam::123456789012:user/pat.signin is not authorized",
            "User: arn:aws:iam::<account>:user/<user> is not authorized",
        ),
        (
            "User: arn:aws:iam::123456789012:user/team/pat is not authorized",
            "User: arn:aws:iam::<account>:user/<user> is not authorized",
        ),
        (
            "User: arn:aws:sts::123456789012:federated-user/pat is not authorized",
            "User: arn:aws:sts::<account>:federated-user/<user> is not authorized",
        ),
        (
            "User: arn:aws:sts::123456789012:assumed-role/Admin/team,pat is not authorized",
            "User: arn:aws:sts::<account>:assumed-role/Admin/<session> is not authorized",
        ),
        (
            "User: arn:aws:iam::123456789012:user/ops/pat,lee@x.io is not authorized",
            "User: arn:aws:iam::<account>:user/<user> is not authorized",
        ),
        (
            "User: arn:aws:iam::123456789012:user/team:prod/pat is not authorized",
            "User: arn:aws:iam::<account>:user/<user> is not authorized",
        ),
        (
            "User: arn:aws:iam::123456789012:user/o'neil\"s/pat is not authorized",
            "User: arn:aws:iam::<account>:user/<user> is not authorized",
        ),
        (
            "User: arn:aws:sts::123456789012:assumed-role/Admin/pat-signin is not authorized",
            "User: arn:aws:sts::<account>:assumed-role/Admin/<session> is not authorized",
        ),
        ("userId AROAEXAMPLEID1234567:pat-signin", "userId AROAEXAMPLEID1234567:<session>"),
    ],
)
def test_an_app_never_reads_who_signed_in(raw: str, masked: str) -> None:
    from kiro_crew.cloud.launch_failure_log import masked_for_app

    assert masked_for_app(raw) == masked
