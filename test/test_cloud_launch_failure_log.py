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

    def test_a_windows_user_name_with_a_space_goes_whole(self):
        assert lfl.failure_log_text("C:\\Users\\Alice Smith\\app") == "~\\app"

    def test_only_the_last_lines_are_kept_and_long_lines_are_marked(self):
        raw = "\n".join(f"line {i}" for i in range(100)) + "\n" + "x" * 900
        lines = lfl.failure_log_text(raw).splitlines()
        assert len(lines) == lfl.FAILURE_LOG_LINES
        assert lines[0] == "line 41"
        assert lines[-1].endswith(" [truncated]")
        assert len(lines[-1]) == lfl.FAILURE_LOG_LINE_CHARS + len(" [truncated]")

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
    async def test_an_unknown_job_is_not_found(self, tmp_path):
        state = _state(tmp_path)
        resp = await close_route.api_cloud_launch_delete(_req(state, "0" * 32))
        assert resp.status == 404
