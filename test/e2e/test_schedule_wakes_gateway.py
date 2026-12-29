"""A chat schedules a wake-up for itself, the gateway restarts, and the wake-up comes once.

One real gateway (the packaged fake ACP backend as its engine, as the other real-gateway
modules boot it), with ``channel_servers.wakes`` left empty, so the schedules use the local
default inbox, and the ``minimal`` fixture's own cron jobs beside it. Nothing of it is on disk
until the first schedule. While a turn of the chat holds, the schedule tools' route is called for that
chat's attested session, as the ``schedule`` tool's MCP leg calls it. The gateway then
restarts before the time. After the time, the chat has exactly one wake-up turn with the
text, nothing is left that could bring a second, and every old job in
``cron-store/crons.json`` is what it was except the run records the old engine stamps on its
own runs (``_RUN_RECORD``).

The attestation is the one the gateway publishes for each session's MCP children
(``session_token_sig.publish_session_token``), written here for this throwaway home because
the fake engine starts no MCP child of its own.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E`` lifts
the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import http.client
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_list_events import _dash, _json
from e2e.test_gateway_boot_matrix import _await_memory_recovery, _Client

from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV, slow_hold_path, slow_hold_trigger
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

_TEXT = "SCHEDULED-WAKE check the release build"
#: How far ahead the wake-up is set: long enough for one restart before it.
_AHEAD_SECS = 60


@contextmanager
def _booted() -> Iterator[tuple[Any, _Client]]:
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in
    from kiro_crew.testing.harness import fake_acp_backend_launcher, spawn_feature_gateway

    with tempfile.TemporaryDirectory(prefix="kc-fake-backend-") as launcher_dir:
        with spawn_feature_gateway(
            fixture="minimal",
            approval="reads",
            crons=True,
            kas_backend=fake_acp_backend_launcher(Path(launcher_dir)),
        ) as handle:
            client = _Client(handle.port, handle.token)
            client.diagnostics = handle.diagnostics
            _await_memory_recovery(client)
            seed_placeholder_sign_in(handle.home)
            yield handle, client


def _served(handle: Any, client: _Client) -> Gateway:
    gateway = Gateway(handle)
    gateway.cookie_client = client  # type: ignore[attr-defined]
    return gateway


def _secret(home: Path, port: int) -> str:
    for path in (home / "run" / f"gateway-{port}.secret", home / ".local_secret"):
        if path.is_file():
            return path.read_text().strip()
    raise AssertionError("the gateway's internal secret is not on disk")


def _attest(home: Path, session_key: str) -> str:
    """The token an MCP child of *session_key* carries, published for this home by a child
    process that resolves the home as the gateway does."""
    token = secrets.token_urlsafe(24)
    script = "import sys\nfrom kiro_crew.session_token_sig import publish_session_token\n"
    script += "publish_session_token(sys.argv[1], sys.argv[2])\n"
    env = {**os.environ, "KIROCREW_HOME": str(home)}
    subprocess.run(
        [sys.executable, "-c", script, token, session_key],
        env=env,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
    )
    return token


def _schedule(handle: Any, session_key: str, token: str) -> str:
    args = {"text": _TEXT, "in_seconds": _AHEAD_SECS}
    body = json.dumps({"op": "schedule", "tool": "schedule", "args": args})
    conn = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=FALLBACK_TIMEOUT_SECS)
    try:
        conn.request(
            "POST",
            "/api/automation",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Internal-Secret": _secret(handle.home, handle.port),
                "X-Session-Key": session_key,
                "X-Session-Token": token,
            },
        )
        answer = conn.getresponse()
        raw = answer.read()
    finally:
        conn.close()
    if answer.status != 200:
        return f"HTTP {answer.status}: {raw[:300]!r}"
    return str(json.loads(raw)["text"])


def _settled(home: Path) -> bool:
    """Whether nothing is left that could bring a second wake-up: no schedule in the new
    store, and nothing waiting in the chat's inbox."""
    from kiro_crew.portable_events.store import SqliteStore

    jobs = home / "channel-host" / "scheduling-store" / "cron-store" / "crons.json"
    if jobs.exists() and json.loads(jobs.read_text()).get("jobs"):
        return False
    port = SqliteStore(home / "channel-host" / "schedule-wakes.db").for_account("crew")
    return not any(box["waiting"] or box["parked"] for box in port.backlog()["inboxes"])


def _wakes_in(gateway: Gateway, chat: str) -> int:
    """The wake-up turns in *chat*, or -1 while a turn holds it (the read answers 409)."""
    reply = gateway._owner_call("GET", f"/v1/crew/chats/{chat}/items?order=asc")
    if reply.status == 409:
        return -1
    items = _json(reply, 200, "items")["data"]
    return sum(
        1
        for item in items
        if item.get("role") == "user"
        and "Wake-up" in json.dumps(item)
        and _TEXT in json.dumps(item)
    )


def _wakes_once_idle(gateway: Gateway, chat: str) -> int:
    """:func:`_wakes_in` once no turn holds *chat*."""
    counts: list[int] = []

    def readable() -> bool:
        counts.append(_wakes_in(gateway, chat))
        return counts[-1] >= 0

    wait_until(readable, timeout=FALLBACK_TIMEOUT_SECS)
    return counts[-1]


#: What the old engine itself stamps on its own jobs when one of them runs. A control run
#: of this scenario on plain main showed these, and only these, changing when a fixture job
#: ran on its own during the wait.
_RUN_RECORD = frozenset(
    {
        "last_run_ts",
        "last_status",
        "last_error",
        "last_result",
        "last_result_ts",
        "last_result_stamp",
        "last_retry_count",
        "last_retry_run_ts",
        "run_generation",
    }
)


def _old_store(home: Path) -> tuple[bytes, list[dict[str, Any]]]:
    """The old store's bytes, and its jobs without the run records the old engine writes."""
    path = home / "cron-store" / "crons.json"
    raw = path.read_bytes() if path.exists() else b""
    jobs = json.loads(raw).get("jobs", []) if raw else []
    return raw, [{k: v for k, v in job.items() if k not in _RUN_RECORD} for job in jobs]


def _job_changes(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[str]:
    """How *new* differs from *old*'s jobs, each read as the old engine reads it; empty when
    they are unchanged. Read so, because the old engine writes a whole record when it saves
    a job: a control run on plain main, with schedules off, showed the fixture's records
    gaining every default field, and ``user_paused`` for its paused job. A job the gateway
    installs for itself (``managed_by``, such as the Bot stale-field wake) may be added at
    its start; no other job may, a schedule above all."""
    from kiro_crew.cron_service.store import _job_from_record, job_record

    def read(job: dict[str, Any]) -> dict[str, Any]:
        record = job_record(_job_from_record(job, warn_on_coercion=False))
        return {k: v for k, v in record.items() if k not in _RUN_RECORD}

    ids = {job.get("id") for job in old}
    now_by_id = {job.get("id"): job for job in new}
    changes = [
        f"added {job.get('id')} {job.get('name')!r}"
        for job in new
        if job.get("id") not in ids and (not job.get("managed_by") or job.get("target_session_key"))
    ]
    for was in old:
        now = now_by_id.get(was.get("id"))
        if now is None:
            changes.append(f"removed {was.get('id')}")
            continue
        before, after = read(was), read(now)
        changes += [
            f"{was['id']}.{k}"
            for k in before.keys() | after.keys()
            if before.get(k) != after.get(k)
        ]
    return changes


@pytest.mark.timeout(600)
def test_a_wake_up_comes_once_after_a_restart_beside_the_old_cron_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import session_key_for
    from kiro_crew.scheduling.default_store import OFF_ENV

    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))
    monkeypatch.delenv(OFF_ENV, raising=False)  # both launches run the default
    with _booted() as (handle, client):
        gateway = _served(handle, client)
        old_jobs = sorted(job["name"] for job in client.get("/api/crons")["jobs"])
        old_bytes, old_defined = _old_store(handle.home)
        unused = [
            p
            for p in ("schedule-wakes.db", "scheduling-store")
            if (handle.home / "channel-host" / p).exists()
        ]
        assert unused == []
        before = gateway._chat_ids()
        key = _dash(gateway, "POST", "/api/chat/slots", {"agent": "default"})["key"]
        (chat,) = gateway._chat_ids() - before
        _dash(
            gateway,
            "POST",
            "/api/chat?ws=1",
            {"slot": key, "message": f"{slow_hold_trigger('schedule')}\nplease hold"},
        )
        session_key = session_key_for(key, "")
        token = _attest(handle.home, session_key)
        # The held turn may not be running yet when the first call comes.
        said = wait_until(
            lambda: (lambda text: text if text.startswith("Set.") else "")(
                _schedule(handle, session_key, token)
            ),
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        set_at = time.time()
        Path(slow_hold_path(str(tmp_path), "schedule")).write_text("go")

        # The old gateway stops with the wake-up still pending; the new one delivers it,
        # however long its start takes.
        # The held turn may still be ending.
        assert _wakes_once_idle(gateway, chat) == 0
        later = handle.restart()
        client = _Client(later.port, later.token)
        client.diagnostics = later.diagnostics
        _await_memory_recovery(client)
        gateway = _served(later, client)

        came = _AHEAD_SECS + FALLBACK_TIMEOUT_SECS
        wait_until(  # flake-ok: a bound past the wake-up's due time, not a race
            lambda: _wakes_in(gateway, chat) >= 1, timeout=came
        )
        came_after = time.time() - set_at
        wait_until(lambda: _settled(later.home), timeout=FALLBACK_TIMEOUT_SECS)
        assert _wakes_once_idle(gateway, chat) == 1
        new_bytes, new_defined = _old_store(later.home)
        assert _job_changes(old_defined, new_defined) == []
        assert set(old_jobs) <= {job["name"] for job in client.get("/api/crons")["jobs"]}
        print(
            json.dumps(
                {
                    "set": said.startswith("Set."),
                    "wakes": 1,
                    "old_jobs": old_jobs,
                    "old_crons_json_bytes_unchanged": new_bytes == old_bytes,
                    "came_after_secs": round(came_after, 1),
                }
            )
        )
