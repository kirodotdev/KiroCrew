"""``ScriptContext`` opens and seeds dashboard sessions with the cron's own credential.

``POST /api/token/local`` refuses a sandboxed child, so the six methods present the
``X-Internal-Secret`` / ``X-Session-Key`` pair ``notify()`` uses plus the run's signed
session token. No bearer token is minted on this path.
"""

from __future__ import annotations

import gc
import io
import json
import urllib.error
from types import SimpleNamespace

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import cron_script
from kiro_crew.cron_script import ScriptContext
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

_JOB = "nightly-dispatch"
# Assembled at runtime so the source never holds a credential-shaped literal: a
# GitHub token with a valid checksum, which is redacted wherever it appears.
_FAKE_KEY = github_classic(seed=11)


class _Resp:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def read(self) -> bytes:
        return json.dumps(self._payload).encode()


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> ScriptContext:
    """A context built from the env contract ``run_script_sandboxed`` sets up."""
    monkeypatch.setenv("_KIROCREW_DIAL_PORT", "7788")
    monkeypatch.setenv("KIROCREW_INTERNAL_SECRET", "tok")
    monkeypatch.delenv("_KIROCREW_SECRET_FILE", raising=False)
    monkeypatch.setenv(STUB_SESSION_TOKEN_ENV, "signed-run-token")
    return ScriptContext(job=SimpleNamespace(id=_JOB, message=""))


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch):
    """Capture every request; answer each path from a per-test table."""
    seen: list = []
    answers: dict[tuple[str, str], object] = {}

    def _urlopen(req, timeout=None):
        seen.append(req)
        key = (req.get_method(), req.full_url.split("7788", 1)[1])
        answer = answers[key]
        if isinstance(answer, Exception):
            raise answer
        return _Resp(answer)

    monkeypatch.setattr(cron_script, "loopback_urlopen", _urlopen)
    return SimpleNamespace(seen=seen, answers=answers)


def _still_loading() -> urllib.error.HTTPError:
    body = json.dumps({"error": "Sessions are still loading.", "code": "session_loading"})
    return _Refused("http://x", 409, "Conflict", {}, io.BytesIO(body.encode()))  # type: ignore[arg-type]


class _Refused(urllib.error.HTTPError):
    """A refusal whose body every reader finds whole."""

    def read(self, *_size) -> bytes:
        self.fp.seek(0)
        return self.fp.read()


def _cron_headers(req) -> dict[str, str]:
    return {
        "secret": req.get_header("X-internal-secret"),
        "key": req.get_header("X-session-key"),
        "token": req.get_header("X-session-token"),
    }


class TestListSessionFolders:
    def test_gets_the_folder_tree_as_the_cron(self, ctx, gateway):
        folders = [{"id": "f1", "name": "Ops"}, {"id": "f2", "name": "Reports"}]
        gateway.answers[("GET", "/api/chat/folders")] = folders

        assert ctx.list_session_folders() == folders

        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat/folders"
        assert req.data is None
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }

    def test_a_non_list_answer_is_an_error(self, ctx, gateway):
        gateway.answers[("GET", "/api/chat/folders")] = {"error": "Token required"}

        with pytest.raises(RuntimeError, match="Token required"):
            ctx.list_session_folders()


class TestListSessions:
    def test_gets_the_slot_list_as_the_cron_and_projects_it(self, ctx, gateway):
        gateway.answers[("GET", "/api/chat/slots")] = [
            {"key": "chat-1", "title": "Ops", "running": True, "memory_mode": "persistent"},
            {"key": "chat-2", "title": "Secret", "memory_mode": "incognito"},
        ]

        rows = ctx.list_sessions()

        assert [(r["slot"], r["status"]) for r in rows] == [("chat-1", "working")]
        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat/slots"
        assert req.get_method() == "GET"
        assert req.data is None
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }

    def test_a_row_without_read_times_reads_unread_unknown(self, ctx, gateway):
        # A member-bound cron's list carries no read_epoch or last_read_ts.
        gateway.answers[("GET", "/api/chat/slots")] = [
            {"key": "chat-1", "unread_ts": "2026-11-26T11:00:00+00:00"},
        ]

        (row,) = ctx.list_sessions()

        assert row["unread"] is None

    def test_a_non_list_answer_is_an_error(self, ctx, gateway):
        gateway.answers[("GET", "/api/chat/slots")] = {"error": "Token required"}

        with pytest.raises(RuntimeError, match="list_sessions.*Token required"):
            ctx.list_sessions()

    def test_a_run_right_after_the_gateway_waits_for_the_chats(self, ctx, gateway, monkeypatch):
        path = ("GET", "/api/chat/slots")
        pauses: list[float] = []

        def _they_are_back(seconds: float) -> None:
            pauses.append(seconds)
            gateway.answers[path] = [{"key": "chat-1", "title": "Ops", "running": True}]

        monkeypatch.setattr(
            cron_script,
            "time",
            SimpleNamespace(monotonic=lambda: 0.0, sleep=_they_are_back),
        )
        gateway.answers[path] = _still_loading()

        assert [row["slot"] for row in ctx.list_sessions()] == ["chat-1"]
        assert len(gateway.seen) == 2 and len(pauses) == 1

    def test_chats_that_never_come_back_are_an_error(self, ctx, gateway, monkeypatch):
        now = [0.0]
        monkeypatch.setattr(
            cron_script,
            "time",
            SimpleNamespace(
                monotonic=lambda: now[0], sleep=lambda seconds: now.append(now.pop() + seconds)
            ),
        )
        gateway.answers[("GET", "/api/chat/slots")] = _still_loading()

        with pytest.raises(RuntimeError, match="session_loading"):
            ctx.list_sessions()
        assert now == [cron_script._CHATS_WAIT_SECS]


class TestCreateSessionFolder:
    def test_posts_the_name_and_returns_the_folder(self, ctx, gateway):
        made = {"id": "f9", "name": "Ops", "parent_id": None}
        gateway.answers[("POST", "/api/chat/folders")] = made

        assert ctx.create_session_folder("Ops") == made

        (req,) = gateway.seen
        assert req.get_method() == "POST"
        assert json.loads(req.data) == {"name": "Ops"}
        assert _cron_headers(req)["key"] == f"cron:{_JOB}"

    def test_a_parent_id_creates_the_folder_inside_that_folder(self, ctx, gateway):
        made = {"id": "f10", "name": "run-7", "parent_id": "f9"}
        gateway.answers[("POST", "/api/chat/folders")] = made

        assert ctx.create_session_folder("run-7", parent_id="f9") == made

        (req,) = gateway.seen
        assert json.loads(req.data) == {"name": "run-7", "parent_id": "f9"}

    def test_an_empty_parent_id_is_left_out_of_the_request(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/folders")] = {"id": "f9"}

        ctx.create_session_folder("Ops", parent_id="")

        (req,) = gateway.seen
        assert "parent_id" not in json.loads(req.data)

    def test_a_refusal_raises_with_the_gateway_reason(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/folders")] = {
            "error": "folder name taken",
            "code": "folder_name_taken",
        }

        with pytest.raises(RuntimeError, match="folder name taken"):
            ctx.create_session_folder("Ops")

    def test_the_name_is_redacted_like_notify(self, ctx, gateway):
        """The name renders in the sidebar, so a credential in it is scrubbed first."""
        gateway.answers[("POST", "/api/chat/folders")] = {"id": "f9"}

        ctx.create_session_folder(f"runs for {_FAKE_KEY}")

        (req,) = gateway.seen
        sent = json.loads(req.data)["name"]
        assert _FAKE_KEY not in sent
        assert "runs for" in sent


class TestOpenSession:
    def test_creates_a_slot_in_the_folder_and_returns_its_key(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/slots")] = {"key": "nightly-dispatch-1", "name": "x"}

        key = ctx.open_session("Nightly", folder_id="f9", agent="worker", model="sonnet")

        assert key == "nightly-dispatch-1"
        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat/slots"
        assert json.loads(req.data) == {
            "name": "Nightly",
            "title": "Nightly",
            "folder_id": "f9",
            "agent": "worker",
            "model": "sonnet",
        }

    def test_muted_is_sent_only_when_asked(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/slots")] = {"key": "chat-79"}

        ctx.open_session("Quiet", muted=True)
        ctx.open_session("Loud")

        sent = [json.loads(req.data) for req in gateway.seen]
        assert [body.get("muted") for body in sent] == [True, None]

    @pytest.mark.parametrize("value", ["true", 1, None])
    def test_a_muted_that_is_not_a_bool_is_refused_before_any_request(self, ctx, gateway, value):
        with pytest.raises(TypeError, match="muted must be True or False"):
            ctx.open_session("Quiet", muted=value)

        assert gateway.seen == []

    def test_background_is_sent_only_when_asked(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/slots")] = {"key": "chat-79"}

        ctx.open_session("Hidden", background=True)
        ctx.open_session("Shown")

        sent = [json.loads(req.data) for req in gateway.seen]
        assert [body.get("background") for body in sent] == [True, None]

    @pytest.mark.parametrize("value", ["true", 1, None])
    def test_a_background_that_is_not_a_bool_is_refused_before_any_request(
        self, ctx, gateway, value
    ):
        with pytest.raises(TypeError, match="background must be True or False"):
            ctx.open_session("Hidden", background=value)

        assert gateway.seen == []

    def test_omitted_fields_are_left_to_the_gateway(self, ctx, gateway):
        """An absent field takes the gateway default; an empty string must not pin one."""
        gateway.answers[("POST", "/api/chat/slots")] = {"key": "chat-77"}

        assert ctx.open_session() == "chat-77"

        (req,) = gateway.seen
        assert json.loads(req.data) == {}

    def test_an_answer_without_a_key_is_an_error(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/slots")] = {"error": "folder not found"}

        with pytest.raises(RuntimeError, match="folder not found"):
            ctx.open_session(folder_id="missing")

    def test_the_name_is_redacted_like_notify(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/slots")] = {"key": "chat-78"}

        ctx.open_session(f"key {_FAKE_KEY} run")

        (req,) = gateway.seen
        sent = json.loads(req.data)
        assert _FAKE_KEY not in sent["name"]
        assert sent["name"].endswith(" run")
        assert sent["title"] == sent["name"]


class TestSendToSession:
    def test_queues_a_turn_on_the_slot_without_streaming(self, ctx, gateway):
        receipt = {"ok": True, "slot": "chat-77"}
        gateway.answers[("POST", "/api/chat?ws=1")] = receipt

        assert ctx.send_to_session("chat-77", "triage the queue") == receipt

        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat?ws=1"
        assert json.loads(req.data) == {"slot": "chat-77", "message": "triage the queue"}

    def test_the_message_is_redacted_like_notify(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat?ws=1")] = {"ok": True, "slot": "chat-77"}

        ctx.send_to_session("chat-77", f"use key {_FAKE_KEY} for the run")

        (req,) = gateway.seen
        sent = json.loads(req.data)["message"]
        assert _FAKE_KEY not in sent
        assert "for the run" in sent

    def test_a_refusal_raises(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat?ws=1")] = {"error": "slot is busy", "code": "busy"}

        with pytest.raises(RuntimeError, match="slot is busy"):
            ctx.send_to_session("chat-77", "hello")


class TestSetSessionMode:
    """``set_session_mode`` asks the gateway for a slot-scoped approval mode.

    The mode is sent as the script gave it. The gateway owns the rule that a
    cron sets only ``trust`` or ``trust_reads`` on a slot it created, and it
    audits each refusal, so no allowlist is duplicated here.
    """

    @pytest.mark.parametrize("mode", ["trust", "trust_reads"])
    def test_posts_the_slot_and_mode_and_returns_the_receipt(self, ctx, gateway, mode):
        receipt = {"ok": True, "mode": mode}
        gateway.answers[("POST", "/api/chat/mode")] = receipt

        assert ctx.set_session_mode("chat-77", mode) == receipt

        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat/mode"
        assert req.get_method() == "POST"
        assert json.loads(req.data) == {"slot": "chat-77", "mode": mode}
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }

    def test_a_mode_the_gateway_refuses_raises_with_its_code(self, ctx, gateway):
        """``yolo`` reaches the gateway as sent; the gateway refuses and audits it."""
        body = json.dumps(
            {
                "ok": False,
                "error": "a scheduled run can set only trust or trust_reads on a session it created",
                "code": "mode_not_allowed",
            }
        ).encode()
        gateway.answers[("POST", "/api/chat/mode")] = urllib.error.HTTPError(
            "http://127.0.0.1:7788/api/chat/mode", 403, "Forbidden", {}, io.BytesIO(body)
        )

        with pytest.raises(RuntimeError, match="mode_not_allowed"):
            ctx.set_session_mode("chat-77", "yolo")

        (req,) = gateway.seen
        assert json.loads(req.data) == {"slot": "chat-77", "mode": "yolo"}

    def test_a_slot_the_cron_did_not_create_raises_with_the_gateway_reason(self, ctx, gateway):
        body = json.dumps(
            {
                "error": "a scheduled run can only control sessions it created itself",
                "code": "not_creator",
            }
        ).encode()
        gateway.answers[("POST", "/api/chat/mode")] = urllib.error.HTTPError(
            "http://127.0.0.1:7788/api/chat/mode", 403, "Forbidden", {}, io.BytesIO(body)
        )

        with pytest.raises(RuntimeError, match="not_creator"):
            ctx.set_session_mode("owner-tab", "trust")

    def test_a_non_dict_answer_is_an_error(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/mode")] = ["unexpected"]

        with pytest.raises(RuntimeError, match="unexpected response"):
            ctx.set_session_mode("chat-77", "trust")


class TestCloseSession:
    """``close_session`` asks the gateway to close one slot, the tab's ✕.

    The gateway owns the rule that a cron closes only a slot it created, so the
    method sends the slot as given and surfaces the gateway's refusal code.
    """

    def test_deletes_the_slot_as_the_cron_and_returns_the_receipt(self, ctx, gateway):
        gateway.answers[("DELETE", "/api/chat/slots/chat-77")] = {"ok": True}

        assert ctx.close_session("chat-77") == {"ok": True}

        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat/slots/chat-77"
        assert req.get_method() == "DELETE"
        assert req.data is None
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }

    def test_a_slot_name_stays_one_path_segment(self, ctx, gateway):
        gateway.answers[("DELETE", "/api/chat/slots/a%2Fb%3Fc")] = {"ok": True}

        ctx.close_session("a/b?c")

        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/chat/slots/a%2Fb%3Fc"

    @pytest.mark.parametrize(
        ("status", "code"),
        [(403, "not_creator"), (403, "owner_only"), (404, "slot_not_found")],
    )
    def test_a_refusal_raises_with_the_gateway_code(self, ctx, gateway, status, code):
        """Another creator's slot, and a slot that is not open (a second close)."""
        body = json.dumps({"error": "refused", "code": code}).encode()
        gateway.answers[("DELETE", "/api/chat/slots/owner-tab")] = urllib.error.HTTPError(
            "http://127.0.0.1:7788/api/chat/slots/owner-tab",
            status,
            "Refused",
            {},
            io.BytesIO(body),
        )

        with pytest.raises(RuntimeError, match=rf"close_session\(\) failed: HTTP {status}.*{code}"):
            ctx.close_session("owner-tab")

    def test_a_non_dict_answer_is_an_error(self, ctx, gateway):
        gateway.answers[("DELETE", "/api/chat/slots/chat-77")] = ["unexpected"]

        with pytest.raises(RuntimeError, match="unexpected response"):
            ctx.close_session("chat-77")


class TestCrewLogAppend:
    """``crew_log_append`` hands the gateway one record for the bound crewmate's log.

    The body carries the TYPE and DATA and nothing else: who wrote it and for whom
    is the gateway's reading of the cron's own credential, so no identity rides in
    the body for a script to set.
    """

    def test_posts_type_and_data_with_the_cron_credential_and_returns_the_receipt(
        self, ctx, gateway
    ):
        receipt = {
            "ok": True,
            "recorded": {"type": "stock_check", "writer": f"cron:{_JOB}", "member": "trader"},
        }
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = receipt

        assert ctx.crew_log_append("stock_check", {"symbol": "AMZN", "price": 187.4}) == receipt

        (req,) = gateway.seen
        assert req.full_url == "http://127.0.0.1:7788/api/agent-panel/dashboard/record"
        assert req.get_method() == "POST"
        assert json.loads(req.data) == {
            "type": "stock_check",
            "data": {"symbol": "AMZN", "price": 187.4},
        }
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }

    def test_a_declared_max_age_rides_in_the_body_and_only_when_given(self, ctx, gateway):
        """``max_age_s`` is the script's freshness promise; omitted, the body is unchanged."""
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = {"ok": True}

        ctx.crew_log_append("stock_check", {"price": 1}, max_age_s=600)
        ctx.crew_log_append("stock_check", {"price": 2})

        first, second = gateway.seen
        assert json.loads(first.data) == {
            "type": "stock_check",
            "data": {"price": 1},
            "max_age_s": 600,
        }
        assert "max_age_s" not in json.loads(second.data)

    def test_the_record_is_redacted_like_a_notification(self, ctx, gateway):
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = {"ok": True}

        ctx.crew_log_append("stock_check", {"note": f"key {_FAKE_KEY} seen"})

        (req,) = gateway.seen
        assert _FAKE_KEY not in req.data.decode()

    def test_a_credential_that_needs_its_key_to_match_is_still_redacted(self, ctx, gateway):
        """``Bearer <token>`` alone passes the redactor and ``authorization: Bearer
        <token>`` does not. The value is judged beside its key, so the token is replaced
        with the redactor's tag, the key stays, and the shape holds -- a value under a
        harmless key is left as it is."""
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = {"ok": True}
        bearer = "Bearer " + "abcdefghijklmnopqrstuvwxyz0123"
        assert cron_script.redact(bearer) == bearer

        ctx.crew_log_append(
            "stock_check",
            {"headers": {"authorization": bearer, "accept": "text/plain"}, "list": [bearer]},
        )

        (req,) = gateway.seen
        sent = json.loads(req.data)["data"]
        assert "abcdefghijklmnopqrstuvwxyz0123" not in json.dumps(sent["headers"])
        assert sent["headers"]["authorization"] == cron_script.REDACTED_CREDENTIAL_TAG
        assert sent["headers"]["accept"] == "text/plain"
        # A list item has no key of its own; it is judged under the list's key.
        assert sent["list"] == [bearer]

    def test_a_value_with_two_tokens_loses_both(self, ctx, gateway):
        """The keyed judgement runs on the cleaned value, so a header carrying a token
        the bare scrub catches AND a bearer only its key reveals keeps neither."""
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = {"ok": True}
        bearer = "Bearer " + "abcdefghijklmnopqrstuvwxyz0123"

        ctx.crew_log_append("stock_check", {"authorization": f"{bearer} {_FAKE_KEY}"})

        (req,) = gateway.seen
        sent = json.loads(req.data)["data"]
        assert sent["authorization"] == cron_script.REDACTED_CREDENTIAL_TAG
        assert "abcdefghijklmnopqrstuvwxyz0123" not in req.data.decode()

    def test_two_keys_that_redact_alike_both_survive(self, ctx, gateway):
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = {"ok": True}
        first = github_classic(seed=21)
        second = github_classic(seed=22)

        ctx.crew_log_append("stock_check", {first: 1, second: 2})

        (req,) = gateway.seen
        data = json.loads(req.data)["data"]
        assert len(data) == 2 and sorted(data.values()) == [1, 2]
        assert first not in req.data.decode() and second not in req.data.decode()

    def test_a_cron_bound_to_no_crewmate_raises_with_the_gateway_code(self, ctx, gateway):
        body = json.dumps(
            {
                "error": "this cron job is bound to no Bot, so it has no crew log to append to",
                "code": "cron_not_member_bound",
            }
        ).encode()
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = urllib.error.HTTPError(
            "http://127.0.0.1:7788/api/agent-panel/dashboard/record",
            403,
            "Forbidden",
            {},
            io.BytesIO(body),
        )

        with pytest.raises(RuntimeError, match="cron_not_member_bound"):
            ctx.crew_log_append("stock_check", {"price": 1})

    def test_a_non_dict_answer_is_an_error(self, ctx, gateway):
        gateway.answers[("POST", "/api/agent-panel/dashboard/record")] = ["unexpected"]

        with pytest.raises(RuntimeError, match="unexpected response"):
            ctx.crew_log_append("stock_check", {"price": 1})


class TestDashboardRead:
    """``dashboard_read`` hands back the bound crewmate's applied page and its values."""

    _PATH = "/api/agent-panel/dashboard/read"

    def test_gets_the_page_as_the_cron_and_returns_the_body(self, ctx, gateway):
        body = {
            "page_html": "<p>hi</p>",
            "page_version": 3,
            "fields": {"goal": "text"},
            "read": {"fields": {"goal": "ship"}, "missing": []},
        }
        gateway.answers[("GET", self._PATH)] = body

        assert ctx.dashboard_read() == body

        (req,) = gateway.seen
        assert req.full_url == f"http://127.0.0.1:7788{self._PATH}"
        assert req.get_method() == "GET"
        assert req.data is None
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }

    def test_a_refusal_raises_with_its_code_in_the_message(self, ctx, gateway):
        body = json.dumps(
            {
                "error": "this cron job is bound to no Bot, so it has no dashboard to read",
                "code": "cron_not_member_bound",
            }
        ).encode()
        gateway.answers[("GET", self._PATH)] = urllib.error.HTTPError(
            f"http://127.0.0.1:7788{self._PATH}", 403, "Forbidden", {}, io.BytesIO(body)
        )

        with pytest.raises(
            RuntimeError, match=r"dashboard_read\(\) failed \(cron_not_member_bound\)"
        ):
            ctx.dashboard_read()

    def test_a_gateway_without_the_door_is_one_clear_line(self, ctx, gateway):
        gateway.answers[("GET", self._PATH)] = urllib.error.HTTPError(
            f"http://127.0.0.1:7788{self._PATH}",
            404,
            "Not Found",
            {},
            io.BytesIO(b"404: Not Found"),
        )

        with pytest.raises(RuntimeError, match=r"gateway_too_old.*update Kiro Crew"):
            ctx.dashboard_read()


#: The member gate's text for a cron bound to a Bot; it names no call a script has.
_MEMBER_SCOPE_DENIED = "This operation requires the owner. Use the member's scoped tools instead."


def _member_scope_refusal(path: str) -> urllib.error.HTTPError:
    """The 403 the member gate answers a cron bound to a Bot on *path*."""
    body = json.dumps({"error": _MEMBER_SCOPE_DENIED, "code": "member_scope_denied"}).encode()
    return urllib.error.HTTPError(
        f"http://127.0.0.1:7788{path}", 403, "Forbidden", {}, io.BytesIO(body)
    )


class TestTheCronCredential:
    def test_an_http_refusal_carries_status_and_body(self, ctx, gateway):
        """A 403 body names the remedy; ``HTTP Error 403: Forbidden`` alone does not."""
        body = json.dumps({"error": "Token required", "code": "token_required"}).encode()
        gateway.answers[("GET", "/api/chat/folders")] = urllib.error.HTTPError(
            "http://127.0.0.1:7788/api/chat/folders", 403, "Forbidden", {}, io.BytesIO(body)
        )

        with pytest.raises(RuntimeError, match="403.*Token required"):
            ctx.list_session_folders()

    @pytest.mark.parametrize(
        "method,path,call",
        [
            ("POST", "/api/chat/slots", lambda c: c.open_session("Nightly", folder_id="f9")),
            ("POST", "/api/chat?ws=1", lambda c: c.send_to_session("chat-77", "triage")),
            ("POST", "/api/chat/mode", lambda c: c.set_session_mode("chat-77", "trust")),
        ],
        ids=["open_session", "send_to_session", "set_session_mode"],
    )
    def test_a_switched_off_gateway_refusal_names_its_code(self, ctx, gateway, method, path, call):
        """The gateway owns the switch. The method surfaces its refusal code."""
        body = json.dumps(
            {
                "error": "session control is disabled in config (agent.session_control)",
                "code": "session_control_disabled",
            }
        ).encode()
        gateway.answers[(method, path)] = urllib.error.HTTPError(
            f"http://127.0.0.1:7788{path}", 403, "Forbidden", {}, io.BytesIO(body)
        )

        with pytest.raises(RuntimeError, match="session_control_disabled"):
            call(ctx)

        (req,) = gateway.seen
        assert req.get_header("X-session-key") == f"cron:{_JOB}"

    @pytest.mark.parametrize(
        "method,path,call",
        [
            ("POST", "/api/chat/slots", lambda c: c.open_session("Nightly", folder_id="f9")),
            ("POST", "/api/chat?ws=1", lambda c: c.send_to_session("chat-77", "triage")),
            ("POST", "/api/chat/mode", lambda c: c.set_session_mode("chat-77", "trust")),
            ("DELETE", "/api/chat/slots/chat-77", lambda c: c.close_session("chat-77")),
        ],
        ids=["open_session", "send_to_session", "set_session_mode", "close_session"],
    )
    def test_a_bot_bound_cron_refusal_names_what_to_use_instead(
        self, ctx, gateway, method, path, call
    ):
        """The gateway's ``member_scope_denied`` text names no call a script can make."""
        gateway.answers[(method, path)] = _member_scope_refusal(path)

        with pytest.raises(RuntimeError) as refused:
            call(ctx)

        assert "member_scope_denied" in str(refused.value)
        assert "a cron bound to a Bot" in str(refused.value)
        assert 'ctx.notify(text, session="origin")' in str(refused.value)

    @pytest.mark.parametrize(
        "method,path,call",
        [
            ("GET", "/api/chat/folders", lambda c: c.list_session_folders()),
            ("GET", "/api/chat/slots", lambda c: c.list_sessions()),
            ("POST", "/api/chat/folders", lambda c: c.create_session_folder("Ops")),
            (
                "POST",
                "/api/agent-panel/dashboard/record",
                lambda c: c.crew_log_append("stock_check", {"price": 1}),
            ),
        ],
        ids=["list_session_folders", "list_sessions", "create_session_folder", "crew_log_append"],
    )
    def test_a_bot_bound_refusal_of_another_call_keeps_only_the_gateway_reason(
        self, ctx, gateway, method, path, call
    ):
        """A call that is not a session call is not told to use ``notify()`` instead."""
        gateway.answers[(method, path)] = _member_scope_refusal(path)

        with pytest.raises(RuntimeError) as refused:
            call(ctx)

        assert _MEMBER_SCOPE_DENIED in str(refused.value)
        assert "a cron bound to a Bot" not in str(refused.value)

    def test_a_transport_failure_raises(self, ctx, gateway):
        gateway.answers[("POST", "/api/chat/slots")] = OSError("connection refused")

        with pytest.raises(RuntimeError, match="connection refused"):
            ctx.open_session("x")

    def test_no_run_token_means_no_token_header(self, monkeypatch, gateway):
        """A directly constructed context outside a run presents only the secret and key."""
        monkeypatch.setenv("_KIROCREW_DIAL_PORT", "7788")
        monkeypatch.setenv("KIROCREW_INTERNAL_SECRET", "tok")
        monkeypatch.delenv("_KIROCREW_SECRET_FILE", raising=False)
        monkeypatch.delenv(STUB_SESSION_TOKEN_ENV, raising=False)
        gateway.answers[("GET", "/api/chat/folders")] = []

        ScriptContext(job=SimpleNamespace(id=_JOB, message="")).list_session_folders()

        (req,) = gateway.seen
        assert req.get_header("X-session-token") is None
        assert req.get_header("X-session-key") == f"cron:{_JOB}"

    def test_the_run_token_stays_in_the_env_for_mcp_children(self, ctx):
        """``call_tool`` servers inherit the token; the context reads it, never pops it."""
        import os

        assert os.environ[STUB_SESSION_TOKEN_ENV] == "signed-run-token"

    def test_notify_still_sends_the_same_credential(self, ctx, gateway):
        gateway.answers[("POST", "/api/send-message")] = {"ok": True}

        ctx.notify("done")

        (req,) = gateway.seen
        assert _cron_headers(req) == {
            "secret": "tok",
            "key": f"cron:{_JOB}",
            "token": "signed-run-token",
        }


class TestARefusalIsStructured:
    """``_post`` returns a refusal a script can branch on without parsing ``error``.

    A script that triggers another job calls ``ctx._post("/api/crons/<id>/run")``
    itself, and a 409 there means either a refused identity or a job that is
    already running. ``status_code`` and ``code`` sit beside the unchanged
    ``error`` text, so every existing ``"error" in result`` check still holds.
    """

    _RUN = f"/api/crons/{_JOB}/run"

    def _refused(self, ctx, gateway, status: int, reason: str, body: bytes) -> dict:
        gateway.answers[("POST", self._RUN)] = urllib.error.HTTPError(
            f"http://127.0.0.1:7788{self._RUN}", status, reason, {}, io.BytesIO(body)
        )
        return ctx._post(self._RUN, {})

    def test_a_json_refusal_carries_its_status_and_code(self, ctx, gateway):
        body = json.dumps(
            {
                "error": "The execution identity is unavailable; Global memory was not used.",
                "code": "member_identity_unavailable",
            }
        ).encode()

        result = self._refused(ctx, gateway, 409, "Conflict", body)

        assert result == {
            "error": f"HTTP 409: {body.decode()}",
            "status_code": 409,
            "code": "member_identity_unavailable",
        }

    def test_a_body_that_is_not_json_has_a_status_and_no_code(self, ctx, gateway):
        result = self._refused(ctx, gateway, 403, "Forbidden", b"Forbidden")

        assert result == {"error": "HTTP 403: Forbidden", "status_code": 403}

    def test_an_empty_body_falls_back_to_the_status_reason(self, ctx, gateway):
        result = self._refused(ctx, gateway, 404, "Not Found", b"")

        assert result == {"error": "HTTP 404: Not Found", "status_code": 404}

    @pytest.mark.parametrize(
        "code",
        ["<script>x</script>", "Has Spaces", "x" * 65, 42, None, ["member_identity_unavailable"]],
        ids=["markup", "spaces", "too-long", "int", "null", "list"],
    )
    def test_a_code_that_is_not_an_identifier_is_dropped(self, ctx, gateway, code):
        """The body is gateway text this process did not write; only an identifier is echoed."""
        body = json.dumps({"error": "job is already running", "code": code}).encode()

        result = self._refused(ctx, gateway, 409, "Conflict", body)

        assert "code" not in result
        assert result["status_code"] == 409

    @pytest.fixture
    def no_cyclic_gc_at_the_recursion_limit(self):
        """Hold the cyclic collector off while the parser sits at the bottom of the stack.

        Collect once at depth zero so garbage the worker inherited pays its
        finalizers where there is stack for them, then disable the collector for
        the deep parse; re-enable and collect at teardown. Spelled as
        ``test_mcp_preflight`` spells it, per
        ``docs/system-specs/common/testing-conventions.md``.
        """
        gc.collect()
        was_enabled = gc.isenabled()
        gc.disable()
        try:
            yield
        finally:
            if was_enabled:
                gc.enable()
            gc.collect()

    def test_a_body_nested_past_the_parser_limit_is_still_a_refusal(
        self, ctx, gateway, no_cyclic_gc_at_the_recursion_limit
    ):
        """``json.loads`` raises RecursionError there, which is not a ValueError."""
        depth = 20_000

        result = self._refused(ctx, gateway, 409, "Conflict", b"[" * depth + b"]" * depth)

        assert result["status_code"] == 409
        assert result["error"].startswith("HTTP 409: ")
        assert "code" not in result

    def test_a_transport_failure_keeps_the_plain_shape(self, ctx, gateway):
        gateway.answers[("POST", self._RUN)] = OSError("connection refused")

        assert ctx._post(self._RUN, {}) == {"error": "connection refused"}
