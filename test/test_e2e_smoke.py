"""E2E smoke tests using ``spawn_feature_gateway`` harness.

Phase 5 of the KiroCrew Testing & Release Plan. These tests spawn a real
gateway subprocess, hit its HTTP endpoints with the token from the READY
line, and verify core functionality works end-to-end.

Gated behind ``KIROCREW_E2E=1`` because they spawn a real gateway process
(5-15s startup). CI runs them on a shared test fleet; local devs opt in.

Requires: ``kiro_crew.testing.harness`` and composable
CLI flags.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import urllib.error
import urllib.request

import pytest

from kiro_crew.testing.wait import wait_until

# Gate all tests behind KIROCREW_E2E so they don't slow down local pytest runs.
pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="E2E smoke tests. Set KIROCREW_E2E=1 to run.",
)


@pytest.fixture(scope="module")
def gateway():
    """Spawn one gateway for all smoke tests (amortize 5-15s startup).

    No state cleanup between tests; each test must be tolerant of
    prior-test side effects, or use a fresh per-test gateway.
    """
    from kiro_crew.testing import fake_acp_backend
    from kiro_crew.testing.harness import spawn_feature_gateway

    previous = os.environ.get("KIROCREW_KIRO_BIN")
    os.environ["KIROCREW_KIRO_BIN"] = str(fake_acp_backend.__file__)
    try:
        with spawn_feature_gateway(fixture="minimal", approval="reads") as handle:
            yield handle
    finally:
        if previous is None:
            os.environ.pop("KIROCREW_KIRO_BIN", None)
        else:
            os.environ["KIROCREW_KIRO_BIN"] = previous


_openers: dict[tuple[int, str], urllib.request.OpenerDirector] = {}


def _opener(gateway) -> urllib.request.OpenerDirector:
    """Return a cookie-jar opener primed with the durable session cookie.

    The harness hands us a one-time *link* token. Re-presenting it as a
    ``?token=`` query param on every request works for normal routes, but
    ``mixed_internal`` routes (/api/crons, /api/lessons, /api/chat/slots,
    /api/artifacts) validate the query token against the revoked-nonce
    denylist and 403 once the link nonce is revoked after first use. So mint
    the durable ``mc_token_<port>`` session cookie once via a normal-path GET
    (which carries the link token and Set-Cookies the session), then send
    that cookie on every later request with no ``?token=`` -- the minted
    session token has a fresh, non-revoked nonce so mixed_internal writes
    pass.

    The cache key is ``(port, token)``, one primed opener per spawned
    gateway. The function-scoped ``acp_gateway`` binds ``--port 0``, so the
    OS can hand a new gateway the port a stopped one used; a port-only key
    would then replay the stopped gateway's session cookie, which the new
    gateway rejects with 403 ``forbidden``. Each spawn mints its own link
    token, so the token tells two gateways on one port apart.
    """
    key = (gateway.port, gateway.token)
    opener = _openers.get(key)
    if opener is None:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        prime = urllib.request.Request(
            f"http://localhost:{gateway.port}/api/status?token={gateway.token}"
        )
        with opener.open(prime, timeout=10):
            pass
        _openers[key] = opener
    return opener


def _api_get(gateway, path: str) -> dict:
    """GET an API endpoint via the session cookie, return parsed JSON."""
    req = urllib.request.Request(f"http://localhost:{gateway.port}{path}")
    with _opener(gateway).open(req, timeout=10) as resp:
        return json.loads(resp.read())


def _api_post(gateway, path: str, body: dict) -> dict:
    """POST to an API endpoint via the session cookie, return parsed JSON."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(f"http://localhost:{gateway.port}{path}", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with _opener(gateway).open(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        with exc:
            error_body = exc.read(4096)
        try:
            failure = json.loads(error_body)
        except (ValueError, UnicodeError):
            failure = None
        code = failure.get("code") if isinstance(failure, dict) else None
        safe_code = (
            code
            if isinstance(code, str)
            and 0 < len(code) <= 64
            and all(char in "abcdefghijklmnopqrstuvwxyz0123456789_" for char in code)
            else "unavailable"
        )
        raise AssertionError(f"HTTP {exc.code}, code={safe_code}") from None


# --- Smoke tests ---


def test_health_check(gateway):
    """Gateway responds to /api/status with uptime and version."""
    data = _api_get(gateway, "/api/status")
    assert "uptime" in data
    assert "version" in data


def test_sessions_list(gateway):
    """Gateway lists sessions (minimal fixture ships one starter session)."""
    data = _api_get(gateway, "/api/sessions")
    assert "sessions" in data
    # minimal fixture ships dashboard_starter.jsonl
    assert data["total"] >= 1


def test_create_chat_slot(gateway):
    """Can create a new chat slot via the API."""
    data = _api_post(gateway, "/api/chat/slots", {})
    assert "key" in data
    slot_key = data["key"]
    assert slot_key  # non-empty string


def test_cron_list_fixture_crons(gateway):
    """Cron list returns the fixture's crons (minimal has 2: active + paused)."""
    data = _api_get(gateway, "/api/crons")
    assert "jobs" in data
    # minimal fixture ships 2 crons
    assert len(data["jobs"]) >= 2


def test_memory_workspace_exists(gateway):
    """Memory workspace directory exists in the seeded home."""
    workspace_dir = gateway.home / "workspace" / "memory"
    assert workspace_dir.is_dir()
    assert (workspace_dir / "preferences.md").is_file()


# --- API round-trip tests ---


def _api_delete(gateway, path: str) -> dict:
    """DELETE an API endpoint via the session cookie, return parsed JSON."""
    req = urllib.request.Request(f"http://localhost:{gateway.port}{path}", method="DELETE")
    with _opener(gateway).open(req, timeout=10) as resp:
        return json.loads(resp.read())


def _api_post_with_session(
    gateway, path: str, body: dict, session_key: str = "dashboard:ui"
) -> dict:
    """POST via the session cookie + X-Session-Key header."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(f"http://localhost:{gateway.port}{path}", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Session-Key", session_key)
    with _opener(gateway).open(req, timeout=30) as resp:
        return json.loads(resp.read())


def test_cron_create_and_delete(gateway):
    """Can create a cron job via API and then delete it."""
    body = {"name": "e2e-test-cron", "every": 3600, "message": "hello from e2e"}
    data = _api_post(gateway, "/api/crons", body)
    assert "id" in data
    job_id = data["id"]
    assert job_id

    try:
        # Verify it appears in the list
        crons = _api_get(gateway, "/api/crons")
        assert any(j["id"] == job_id for j in crons["jobs"])
    finally:
        _api_delete(gateway, f"/api/crons/{job_id}")


def test_lessons_create_and_list(gateway):
    """Can create a lesson and see it in the list."""
    body = {"rule": "e2e test lesson", "category": "knowledge"}
    _api_post_with_session(gateway, "/api/lessons", body)

    data = _api_get(gateway, "/api/lessons")
    assert "lessons" in data
    assert any("e2e test lesson" in str(lesson) for lesson in data["lessons"])


def test_chat_slot_lifecycle(gateway):
    """Create a slot, get its detail, then delete it."""
    create_data = _api_post(gateway, "/api/chat/slots", {})
    slot_key = create_data["key"]
    assert slot_key

    try:
        detail = _api_get(gateway, f"/api/chat/slots/{slot_key}")
        assert detail["key"] == slot_key
        assert "messages" in detail
    finally:
        _api_delete(gateway, f"/api/chat/slots/{slot_key}")


def test_session_detail(gateway):
    """Can fetch detail for the fixture-seeded session (returns message list).

    The minimal fixture ships ``dashboard_starter.jsonl`` -- assert against
    that known session rather than depending on ambient state.
    """
    sessions = _api_get(gateway, "/api/sessions")
    assert sessions["total"] >= 1, "minimal fixture must seed at least one session"
    # Use the fixture-seeded session (known precondition)
    first_key = sessions["sessions"][0]["key"]

    detail = _api_get(gateway, f"/api/sessions/{first_key}")
    assert isinstance(detail, list)


def test_session_search(gateway):
    """Session search endpoint returns results without errors."""
    data = _api_get(gateway, "/api/sessions/search?q=test")
    assert "sessions" in data


# --- Send -> assert (fake ACP backend) ---------------------------------------
#
# The control-plane tests above never exercise a model turn. This section
# stands up a *fake* ACP backend and drives a real chat turn end-to-end
# (gateway HTTP -> chat runner -> subprocess spawn -> ACP handshake -> streamed
# agent_message_chunk -> assembled assistant reply), fully offline.
#
# Seam: the gateway's provider already defaults to ``acp`` (the minimal fixture
# omits ``agent.provider``), so pointing ``KIROCREW_KIRO_BIN`` at the fake makes
# a turn spawn the fake instead of a real ``kiro-cli`` -- no new provider enum,
# no config-key override, nothing remotely selectable.


@pytest.fixture()
def acp_gateway(monkeypatch):
    """Gateway whose ``kiro-cli`` is the offline fake ACP backend.

    Function-scoped (separate from the module ``gateway``): only these tests
    want the fake wired in, and it must not leak ``KIROCREW_KIRO_BIN`` into the
    control-plane gateway. ``monkeypatch`` restores the env on teardown.
    """
    from kiro_crew.testing import fake_acp_backend
    from kiro_crew.testing.harness import spawn_feature_gateway

    # Execute the packaged fake itself so readiness probes and ACP turns use
    # the same deterministic backend rather than a test-only copy.
    monkeypatch.setenv("KIROCREW_KIRO_BIN", str(fake_acp_backend.__file__))

    with spawn_feature_gateway(fixture="minimal", approval="reads") as handle:
        # The KIROCREW_KIRO_BIN seam only fires when the provider resolves to
        # ``acp`` (the minimal fixture omits ``agent.provider``, which defaults
        # to acp). Fail fast with a clear message if that assumption ever
        # breaks, rather than surfacing it 60s later as a "no reply" timeout.
        cfg = handle.home / "config.json"
        if cfg.is_file():
            provider = (
                json.loads(cfg.read_text(encoding="utf-8")).get("agent", {}).get("provider", "acp")
            )
            assert provider == "acp", (
                "acp_gateway needs provider=acp for the KIROCREW_KIRO_BIN seam; "
                f"minimal fixture resolved provider={provider!r}"
            )
        yield handle


def _await_assistant_reply(gateway, slot: str, timeout: float = 60.0) -> dict:
    """Poll a slot's history until a non-empty assistant reply appears."""

    def _reply() -> dict | None:
        detail = _api_get(gateway, f"/api/chat/slots/{slot}")
        for msg in detail.get("messages", []):
            if msg.get("role") == "assistant" and str(msg.get("content", "")).strip():
                return msg
        return None

    return wait_until(
        _reply,
        timeout=timeout,
        interval=0.5,
        describe=lambda: f"no non-empty assistant reply within {timeout:.0f}s",
    )


def test_chat_send_receives_reply(acp_gateway):
    """A chat turn against the fake ACP backend yields a non-empty reply.

    This is the send->assert gate: it proves the whole gateway<->subprocess<->
    ACP path works (spawn, initialize/session-new handshake, prompt, streamed
    ``agent_message_chunk``, reply assembly + persistence) with a deterministic
    offline backend -- no Bedrock, no network, no auth.
    """
    created = _api_post(acp_gateway, "/api/chat/slots", {})
    slot = created["key"]
    agent = created["agent"]
    assert slot
    assert isinstance(agent, str) and agent.strip()

    # ws=1: POST returns immediately; the reply is delivered over the WebSocket
    # AND persisted to the slot's message history, which we poll below.
    _api_post(
        acp_gateway,
        "/api/chat?ws=1",
        {"message": "ping", "slot": slot, "agent": agent},
    )

    reply = _await_assistant_reply(acp_gateway, slot)
    # Search the serialized message so the assertion doesn't couple to the
    # exact content field name after display preparation/redaction.
    assert "pong from the fake ACP backend" in json.dumps(reply)


def test_a_chat_turn_writes_nothing_under_the_real_home(tmp_path, monkeypatch):
    """A harness gateway's chat folders land beside its own home, never under HOME.

    The suite's floor exports a per-test ``KIROCREW_WORKSPACE``; a harness used
    outside it (a module-scoped gateway, a real-gateway check script) has none,
    so it is cleared here, and HOME points at a folder this test owns.
    """
    from kiro_crew.testing import fake_acp_backend
    from kiro_crew.testing.harness import harness_workspace_root, spawn_feature_gateway

    os_home = tmp_path / "os-home"
    os_home.mkdir()
    monkeypatch.setenv("HOME", str(os_home))
    monkeypatch.setenv("USERPROFILE", str(os_home))
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    monkeypatch.setenv("KIROCREW_KIRO_BIN", str(fake_acp_backend.__file__))
    with spawn_feature_gateway(fixture="minimal", approval="reads") as handle:
        created = _api_post(handle, "/api/chat/slots", {})
        slot = created["key"]
        _api_post(
            handle,
            "/api/chat?ws=1",
            {"message": "ping", "slot": slot, "agent": created["agent"]},
        )
        _await_assistant_reply(handle, slot)
        # The gateway creates its workspace root as it resolves it at boot.
        made_beside = harness_workspace_root(handle.home).is_dir()
    # Only the workspace root: the sign-in staging folder is anchored to HOME on
    # purpose (``kiro_prerequisite_identity_store``).
    assert not (os_home / "workplace").exists()
    assert made_beside


def test_chat_tool_call_renders(acp_gateway):
    """A ``[[TOOL]]`` prompt drives the fake's tool-call path end-to-end.

    The fake emits a ``tool_call`` update + a ``tool_call_update`` (no
    permission) before the reply. Asserting the final reply still arrives
    proves the gateway processed the tool-call updates without stalling the
    turn -- the offline tool-card coverage the Playwright E2E builds on. The
    ``[[PERMISSION]]`` approval-modal path needs a UI to resolve the modal, so
    it is exercised by Playwright, not this headless suite.
    """
    created = _api_post(acp_gateway, "/api/chat/slots", {})
    slot = created["key"]
    agent = created["agent"]
    assert slot
    assert isinstance(agent, str) and agent.strip()

    _api_post(
        acp_gateway,
        "/api/chat?ws=1",
        {"message": "please [[TOOL]] run the demo", "slot": slot, "agent": agent},
    )

    reply = _await_assistant_reply(acp_gateway, slot)
    assert "pong from the fake ACP backend" in json.dumps(reply)


def _write_ledger_item(home, cwd, slot: str, state: str) -> None:
    """Write one work-ledger item for *slot* into the gateway's data home, as a worker report would."""
    import subprocess
    import sys

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    code = (
        "import json,sys; from kiro_crew.work_ledger_store import conductor_dir, items_dir; "
        "from kiro_crew.work_ledger_records import ConductorRecord; k=sys.argv[1]; "
        "d=items_dir(k); d.mkdir(parents=True, exist_ok=True); "
        "c=conductor_dir(k)/'conductor.json'; "
        "c.exists() or c.write_text(json.dumps(ConductorRecord(slot_key=k, goal='e2e').to_dict())); "
        "(d/'it_e2e00001.json').write_text(json.dumps({'item_id':'it_e2e00001','title':'e2e','state':sys.argv[2]}))"
    )
    env = dict(os.environ, KIROCREW_HOME=str(home))
    subprocess.run(
        [sys.executable, "-c", code, slot, state],
        env=env,
        cwd=cwd,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _await_identity_record(gateway) -> None:
    """Wait for the identity record the CLI's sign-in checks its gateway against.

    The gateway writes ``run/gateway-<port>.pid`` and its ``.start`` token on a
    background task after its READY line, and ``kirocrew chat --headless`` sends its
    local secret only to the pid that record names. A CLI started before the record
    lands is refused and exits without opening a chat.
    """
    from kiro_crew.instances import run_marker

    record_path = gateway.home / run_marker.RUN_DIR_NAME / run_marker.pid_file_name(gateway.port)

    def _published() -> bool:
        record = run_marker.read_pid_record_path(record_path)
        return (
            record is not None
            and record[0] == gateway.proc.pid
            and bool(record[1])
            and record[1] == run_marker.pid_start_token(record[0])
        )

    wait_until(_published, describe=lambda: f"no identity record at {record_path}")


def test_headless_cli_conductor_until_done(acp_gateway, tmp_path):
    """``kirocrew chat --headless --mode conductor --until-done`` runs end to end.

    The CLI opens a conductor-mode chat on the agent ``agent.crew_mode_agent``
    resolves, puts it in Trust, seeds it, and keeps polling past the idle turn while
    the ledger still has an open item (its per-poll stderr line says so); it ends
    with exit 0 only once every item is terminal, and its ``--json`` names the
    resolved agent and the transcript.
    """
    import queue
    import subprocess
    import sys
    import threading

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    env = dict(
        os.environ,
        KIROCREW_HOME=str(acp_gateway.home),
        KIROCREW_PORT=str(acp_gateway.port),
        KIROCREW_HEADLESS_POLL_SECS="1",
    )

    def _rows():
        rows = _api_get(acp_gateway, "/api/chat/slots")
        return rows.get("slots", []) if isinstance(rows, dict) else rows

    before = {r["key"] for r in _rows()}
    _await_identity_record(acp_gateway)
    argv = [sys.executable, "-m", "kiro_crew", "chat", "--headless", "-m", "ping"]
    argv += ["--mode", "conductor", "--approval-mode", "trust", "--until-done"]
    argv += ["--idle-grace", "300", "--timeout", "240", "--json"]
    proc = subprocess.Popen(
        argv,
        env=env,
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    lines: "queue.Queue[str]" = queue.Queue()
    err_seen: list[str] = []
    reader = threading.Thread(target=lambda: [lines.put(line) for line in proc.stderr], daemon=True)
    reader.start()

    def _stderr_tail() -> str:
        while not lines.empty():
            err_seen.append(lines.get())
        return "".join(err_seen[-20:])

    def _raise_if_cli_exited() -> None:
        # An ended CLI opens no chat and prints no poll: fail now, with what it said.
        if proc.poll() is None:
            return
        reader.join(timeout=FALLBACK_TIMEOUT_SECS)
        printed = proc.stdout.read().strip()[-2000:]
        raise AssertionError(
            f"the headless CLI exited {proc.returncode}: {printed}\n{_stderr_tail()}"
        )

    def _idle_poll_with_open_item():
        # A poll that found the root idle and one item still open, after the reply.
        _stderr_tail()
        if any("busy=0 items_open=1 items_total=1" in line for line in err_seen):
            return True
        _raise_if_cli_exited()
        return False

    try:

        def _new_slot():
            _raise_if_cli_exited()
            # The home's own first chat can come up after *before* was read.
            new = (r for r in _rows() if r.get("key") not in before)
            return next((r for r in new if r.get("trust")), None)

        slot = wait_until(_new_slot, describe=lambda: "no trusted headless slot: " + _stderr_tail())
        assert slot.get("crew_mode_agent")
        _write_ledger_item(acp_gateway.home, tmp_path, slot["key"], "open")
        _await_assistant_reply(acp_gateway, slot["key"])
        # The seed turn opens with the gateway's own nobody-typed marker.
        users = [
            m
            for m in _api_get(acp_gateway, f"/api/chat/slots/{slot['key']}").get("messages", [])
            if m.get("role") == "user"
        ]
        assert str(users[0].get("content", "")).startswith("[headless run cli:")
        wait_until(
            _idle_poll_with_open_item,
            describe=lambda: "no idle poll with an open item: " + "".join(err_seen[-5:]),
        )
        assert proc.poll() is None  # it saw the idle turn with an open item and kept going
        _write_ledger_item(acp_gateway.home, tmp_path, slot["key"], "accepted")
        out = proc.stdout.read() if proc.wait(timeout=FALLBACK_TIMEOUT_SECS) is not None else ""
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, _stderr_tail()
    result = json.loads(out.strip().splitlines()[-1])
    assert result["status"] == "done" and result["completed"] is True and result["asks"] == 0
    assert result["mode"] == "conductor" and result["agent"]["name"] == slot["agent"]
    assert result["agent"]["source"] in ("default", "config", "fallback")
    assert result["items"] == {"total": 1, "terminal": 1, "open": 0}
    assert result["transcript"].endswith(f"dashboard_{slot['key']}.jsonl")


def test_headless_cli_detach_leaves_the_run_to_the_gateway(acp_gateway, tmp_path):
    """``--detach`` exits 0 once the seed's turn has started, and closes nothing.

    The CLI opens a Trust conductor chat, seeds it and exits with ``status:
    detached``. After it is gone the chat is still listed, still in Trust, its
    turn answers, and a later send to it runs another turn: the run is the
    gateway's, as a dashboard chat is.
    """
    import subprocess
    import sys

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    env = dict(
        os.environ,
        KIROCREW_HOME=str(acp_gateway.home),
        KIROCREW_PORT=str(acp_gateway.port),
        KIROCREW_HEADLESS_POLL_SECS="1",
    )

    def _rows():
        rows = _api_get(acp_gateway, "/api/chat/slots?crew=all")
        return {r["key"]: r for r in (rows.get("slots", []) if isinstance(rows, dict) else rows)}

    before = set(_rows())
    _await_identity_record(acp_gateway)
    argv = [sys.executable, "-m", "kiro_crew", "chat", "--headless", "-m", "ping"]
    argv += ["--mode", "conductor", "--approval-mode", "trust", "--detach", "--json"]
    done = subprocess.run(
        argv,
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, f"{done.stdout[-2000:]}\n{done.stderr[-2000:]}"
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["status"] == "detached" and result["exit_code"] == 0 and result["started"]
    key = result["slot"]
    assert key not in before and result["mode"] == "conductor"
    # The CLI is gone; the chat it opened is not.
    rows = _rows()
    assert key in rows and rows[key].get("trust") and rows[key].get("crew_mode_agent")
    _await_assistant_reply(acp_gateway, key)
    follow_up = {"message": "pong", "slot": key, "agent": rows[key].get("agent", "")}
    _api_post(acp_gateway, "/api/chat?ws=1", follow_up)

    def _second_answer():
        msgs = _api_get(acp_gateway, f"/api/chat/slots/{key}").get("messages", [])
        return sum(1 for m in msgs if m.get("role") == "assistant" and m.get("content")) >= 2

    wait_until(_second_answer, describe=lambda: f"no second answer in {key}")
    assert key in _rows()


def _plant_usage_row(home, cwd, slot: str, credits: float) -> float:
    """Write one billed turn of *credits* for *slot* into the gateway's usage store, now.

    Returns what the store then holds for the slot over the last day, read the way
    ``kirocrew chat --headless`` reads it, so the caller knows the row is visible.
    """
    import subprocess
    import sys

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    code = (
        "import sys; from kiro_crew.acp.types import TurnUsage; "
        "from kiro_crew.dashboard.handlers.usage import persist_token_record; "
        "from kiro_crew.dashboard.handlers.usage_spend import slot_turn_usage; "
        "persist_token_record(sys.argv[1], 'e2e', TurnUsage(credits=float(sys.argv[2]))); "
        "print(sum(float(r.get('credits', 0.0)) for r in slot_turn_usage(sys.argv[1], 1)))"
    )
    env = dict(os.environ, KIROCREW_HOME=str(home))
    done = subprocess.run(
        [sys.executable, "-c", code, slot, str(credits)],
        env=env,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return float(done.stdout.strip().splitlines()[-1])


def test_headless_cli_keep_open_then_continue_slot(acp_gateway, tmp_path):
    """A ``--keep-open`` run leaves its chat open and a ``--continue-slot`` run continues it.

    Run 1 (``-m ping --approval-mode trust --keep-open``) ends ``done`` and its chat is
    still listed. Run 2 (``-m pong --continue-slot <slot>``) ends ``done`` on the same
    slot: the chat's history holds two nobody-typed user rows, each opening with its
    own run's ``[headless run cli:<run_id>]`` marker, and an assistant reply after the
    second; run 2, the last, closes the chat.

    Spend: the stub backend bills nothing, so between the runs the test writes one
    billed turn of 7 credits for the slot into the usage store both runs read. Run 2
    counts spend from its own start, so it must not count that earlier turn: its
    ``credits`` are a number below 7 and no more than run 1's. That proves a turn
    finished before a ``--continue-slot`` run started is not counted again by it; it
    does not prove run 2 counts its own billed turns, which the stub cannot produce.
    """
    import subprocess
    import sys

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    env = dict(
        os.environ,
        KIROCREW_HOME=str(acp_gateway.home),
        KIROCREW_PORT=str(acp_gateway.port),
        KIROCREW_HEADLESS_POLL_SECS="1",
    )

    def _listed() -> set[str]:
        rows = _api_get(acp_gateway, "/api/chat/slots")
        return {r["key"] for r in (rows.get("slots", []) if isinstance(rows, dict) else rows)}

    def _run(*flags: str) -> dict:
        argv = [sys.executable, "-m", "kiro_crew", "chat", "--headless", *flags]
        argv += ["--timeout", "240", "--json"]
        proc = subprocess.Popen(
            argv,
            env=env,
            cwd=tmp_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            # communicate drains both pipes, so a chatty stderr cannot stall the CLI.
            # A stub-backend run ends in seconds: a stuck one fails here, inside the
            # CLI's own --timeout, as the conductor test's wait does.
            out, err = proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
        tail = err[-2000:]
        assert proc.returncode == 0, f"the headless CLI exited {proc.returncode}: {out}\n{tail}"
        return json.loads(out.strip().splitlines()[-1])

    _await_identity_record(acp_gateway)
    first = _run("-m", "ping", "--approval-mode", "trust", "--keep-open")
    assert first["status"] == "done" and first["completed"] is True and first["asks"] == 0
    slot = first["slot"]
    assert slot and first["unclosed"] == []
    assert slot in _listed()  # left open for the next round

    assert _plant_usage_row(acp_gateway.home, tmp_path, slot, 7.0) >= 7.0

    second = _run("-m", "pong", "--continue-slot", slot)
    assert second["status"] == "done" and second["completed"] is True and second["asks"] == 0
    assert second["slot"] == slot and second["run_id"] != first["run_id"]
    assert slot not in _listed()  # the last run closed it

    for result in (first, second):
        assert isinstance(result["credits"], (int, float))
    assert second["credits"] < 7.0
    assert second["credits"] <= first["credits"] + 1e-6

    # The closed chat's archived history, at the transcript path the run names.
    with open(second["transcript"], encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    turns = [r for r in rows if r.get("role") in ("user", "assistant")]
    users = [i for i, r in enumerate(turns) if r["role"] == "user"]
    assert [str(turns[i].get("content", "")).split("]", 1)[0] for i in users] == [
        f"[headless run cli:{first['run_id']}",
        f"[headless run cli:{second['run_id']}",
    ]
    assert any(
        r["role"] == "assistant" and str(r.get("content", "")).strip()
        for r in turns[users[-1] + 1 :]
    )


def test_headless_cli_files_and_names_its_chat(acp_gateway, tmp_path):
    """``--folder PATH --title TEXT`` file and name the new chat; an unknown folder opens none.

    Run 1 (``--folder Bots/Slack --title "thread 42" --keep-open``) ends ``done`` and its
    chat is listed in that folder under that title. Run 2 names a folder that does not
    exist: it exits 1 before any chat opens, and the folder is not created.
    """
    import subprocess
    import sys

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    env = dict(
        os.environ,
        KIROCREW_HOME=str(acp_gateway.home),
        KIROCREW_PORT=str(acp_gateway.port),
        KIROCREW_HEADLESS_POLL_SECS="1",
    )

    def _rows():
        rows = _api_get(acp_gateway, "/api/chat/slots?crew=all")
        return {r["key"]: r for r in (rows.get("slots", []) if isinstance(rows, dict) else rows)}

    def _run(*flags: str) -> subprocess.CompletedProcess:
        argv = [sys.executable, "-m", "kiro_crew", "chat", "--headless", "-m", "ping", *flags]
        return subprocess.run(
            [*argv, "--timeout", "240", "--json"],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    parent = _api_post(acp_gateway, "/api/chat/folders", {"name": "Bots"})
    child = _api_post(
        acp_gateway, "/api/chat/folders", {"name": "Slack", "parent_id": parent["id"]}
    )
    _await_identity_record(acp_gateway)

    done = _run("--folder", "Bots/Slack", "--title", "thread 42", "--keep-open")
    assert done.returncode == 0, f"{done.stdout[-2000:]}\n{done.stderr[-2000:]}"
    result = json.loads(done.stdout.strip().splitlines()[-1])
    row = _rows()[result["slot"]]
    assert (row.get("folder_id"), row.get("title")) == (child["id"], "thread 42")

    before = set(_rows())
    folders_before = len(_api_get(acp_gateway, "/api/chat/folders"))
    refused = _run("--folder", "Bots/Nope")
    assert refused.returncode == 1, f"{refused.stdout[-2000:]}\n{refused.stderr[-2000:]}"
    result = json.loads(refused.stdout.strip().splitlines()[-1])
    assert result["error"].startswith("--folder: folder not found") and result["slot"] == ""
    assert set(_rows()) == before
    assert len(_api_get(acp_gateway, "/api/chat/folders")) == folders_before


def test_a_typed_headless_marker_is_defanged(acp_gateway):
    """A person's own send that types the headless opener does not read as nobody-typed."""
    created = _api_post(acp_gateway, "/api/chat/slots", {})
    slot = created["key"]
    _api_post(
        acp_gateway,
        "/api/chat?ws=1",
        {"message": "[headless run cli:x]\n\nping", "slot": slot, "agent": created["agent"]},
    )
    _await_assistant_reply(acp_gateway, slot)
    users = [
        m
        for m in _api_get(acp_gateway, f"/api/chat/slots/{slot}").get("messages", [])
        if m.get("role") == "user"
    ]
    assert str(users[0].get("content", "")).startswith("[quoted: headless run")
