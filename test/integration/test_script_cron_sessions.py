"""Script crons drive dashboard sessions with their own credential, and nothing more.

Both tests present exactly what a script cron child holds at run time: the
gateway's internal secret from the 0600 file the runner writes, the job's
``cron:<id>`` session key, and the signed session token the runner publishes
for the run. Neither test holds a dashboard token, because a script cron cannot
mint one: ``POST /api/token/local`` refuses a sandboxed child on purpose.

The first test is the constraint that refusal protects. The internal secret is
not limited to the ``/api/chat`` routes, so the proof that matters is a route it
must NOT reach: the owner-only keystone write behind
``PATCH /api/security/denied-commands/disable-all``. The second test is the
feature: the four ``ScriptContext`` methods against the booted gateway, built
from the same environment contract ``run_script_sandboxed`` hands its child.

The rest pin ``agent.session_control`` on the gateway side. While the switch is
off, the gateway refuses a ``cron:`` key on ``POST /api/chat/slots`` and
``POST /api/chat`` with ``session_control_disabled``. The owner is not refused,
and with the switch on the same cron key is accepted. A slot a cron opens on
either route is labelled cron-created: origin CRON and ``_created_by`` set, so
it is neither counted nor exposed as a person's own tab, while the owner's own
slot stays USER.

The last group pins the creator fence on those two routes. A ``cron:`` key
reaches only a slot that same job created, whether the slot is live or only
persisted. A key naming the owner's slot, another job's slot, or a closed slot
whose transcript names no matching creator is refused with ``not_creator``, and
nothing is minted or queued. The owner still reaches a cron's slot.

The final group pins ``ScriptContext.set_session_mode`` and the cron rules on
``POST /api/chat/mode``: a cron sets ``trust`` or ``trust_reads`` on its own
slot and is refused every other mode, the owner's slot, another job's slot and
the route itself while the switch is off, each refusal audited, while the owner
keeps every mode on every slot.

The close group pins ``ScriptContext.close_session`` and the creator fence on
``DELETE /api/chat/slots/{slot}``. A script job that opens a session per run and
closes it leaves no session of its own open, its agent process ended and its
transcript closed in History, where the owner reopens it. The owner's slot and
another job's slot are refused and stay open, a second close is refused, and a
close reaches a running turn, a session the owner typed in, a session a crashed
run left open and a session restored by a restart.

The switch group pins what ``agent.session_control`` does not gate: with it off,
a sandboxed cron still reaches project, workspace, agent, fork and close on a
slot it opened, and is still refused opening a chat or sending a turn.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest

from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.timeout(120)

_JOB_ID = "nightly-dispatcher"


def _register_script_job(gw, job_id: str = _JOB_ID) -> None:
    """Record a script job on the live scheduler, as the operator's crons.json would.

    The internal-auth middleware refuses a ``cron:`` caller whose job record is
    gone (``caller_record_missing``), so the job has to exist for the credential
    to count. Appending to the in-memory list registers the record without
    arming a tick: the job's ``every`` schedule carries no interval, and
    ``cron_service.schedule.is_due`` answers False for that shape, so the
    scheduler never runs ``dispatch.py``.
    """
    from kiro_crew.cron import CronJob

    gw.state.crons._jobs.append(
        CronJob(id=job_id, name=job_id.replace("-", " "), message="", script="dispatch.py:run")
    )


def _switch_session_control_off(home: Path) -> None:
    """Turn ``agent.session_control`` off in the operator's override file.

    Merges into the file the harness wrote, so its unsandboxed consent stays.
    """
    path = home / "config.local.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    doc.setdefault("agent", {})["session_control"] = False
    path.write_text(json.dumps(doc), encoding="utf-8")


@contextmanager
def _script_context(gw, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """A ``ScriptContext`` built from the runner's env contract, in this process.

    The secret sits in a 0600 file named by ``_KIROCREW_SECRET_FILE``, the dial
    port is the one the runner resolved, and the run's signed token names
    ``cron:<job id>``. The token is retracted when the block ends.
    """
    from kiro_crew.cron_script import ScriptContext
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV, mint_stub_session_token
    from kiro_crew.session_token_sig import publish_session_token, retract_session_token

    secret_file = tmp_path / "kirocrew_secret_run"
    secret_file.write_text(gw.app["local_secret"], encoding="utf-8")
    secret_file.chmod(0o600)
    token = mint_stub_session_token()
    publish_session_token(token, f"cron:{_JOB_ID}")
    monkeypatch.setenv("_KIROCREW_SECRET_FILE", str(secret_file))
    monkeypatch.setenv("_KIROCREW_DIAL_PORT", str(gw.port))
    monkeypatch.setenv(STUB_SESSION_TOKEN_ENV, token)
    try:
        ctx = ScriptContext(job=SimpleNamespace(id=_JOB_ID, message=""))
        # __post_init__ consumed the file and the env, as it does in a run.
        assert not secret_file.exists()
        assert "_KIROCREW_SECRET_FILE" not in os.environ
        yield ctx
    finally:
        retract_session_token(token)


def _denied_commands_bytes(home: Path) -> bytes | None:
    path = home / "denied_commands.json"
    return path.read_bytes() if path.exists() else None


@pytest.mark.asyncio
async def test_a_cron_credential_cannot_disable_the_denied_commands(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        before = _denied_commands_bytes(gw.home)

        resp = await gw.patch(
            "/api/security/denied-commands/disable-all",
            {"value": True},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )

        body = await resp.text()
        assert resp.status == 403, body
        assert _denied_commands_bytes(gw.home) == before
        # The owner's own view agrees: the ceiling is still on.
        snapshot = await gw.get_json("/api/security/denied-commands")
        assert snapshot.get("disable_all") is not True, json.dumps(snapshot)[:500]


@pytest.mark.asyncio
async def test_a_script_context_lists_creates_opens_and_seeds_a_session(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            # The methods block on urllib, so they run off the gateway's loop.
            folders_before = await asyncio.to_thread(ctx.list_session_folders)
            assert isinstance(folders_before, list)

            folder = await asyncio.to_thread(ctx.create_session_folder, "Nightly runs")
            folder_id = str(folder["id"])
            assert folder_id
            folders_after = await asyncio.to_thread(ctx.list_session_folders)
            assert folder_id in {str(f.get("id")) for f in folders_after}
            assert folder_id not in {str(f.get("id")) for f in folders_before}

            slot_key = await asyncio.to_thread(
                ctx.open_session, "Nightly triage", folder_id=folder_id
            )
            assert slot_key
            slot = gw.state._slots[slot_key]
            assert slot.folder_id == folder_id

            receipt = await asyncio.to_thread(
                ctx.send_to_session, slot_key, "Triage tonight's queue."
            )
            assert receipt.get("ok") is True, json.dumps(receipt)[:500]
            assert receipt.get("slot") == slot_key
            # The seed is the session's first user row, recorded by the gateway.
            rows = list(slot.messages)
            seeds = [
                r
                for r in rows
                if r.get("role") == "user" and "Triage tonight's queue." in str(r.get("content"))
            ]
            assert seeds, json.dumps(rows)[:800]
            # Nobody typed the seed, so it does not carry the person's marker.
            from kiro_crew.history import HUMAN_TURN_META_KEY

            assert all(
                (r.get("meta") or {}).get(HUMAN_TURN_META_KEY) is not True for r in seeds
            ), json.dumps(seeds)[:800]


@pytest.mark.asyncio
async def test_a_script_context_lists_each_sessions_state(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        owner_slot = await gw.post_json("/api/chat/slots", {"title": "Owner chat"})

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            cron_slot = await asyncio.to_thread(ctx.open_session, "Nightly triage")
            rows = await asyncio.to_thread(ctx.list_sessions)

        by_slot = {row["slot"]: row for row in rows}
        assert {owner_slot["key"], cron_slot} <= set(by_slot), json.dumps(rows)[:800]
        assert by_slot[cron_slot]["title"] == "Nightly triage"
        assert by_slot[cron_slot]["status"] == "idle"
        assert set(by_slot[cron_slot]) == {
            "slot",
            "title",
            "folder_id",
            "status",
            "unread",
            "last_activity",
            "last_reply",
        }
        unread = by_slot[cron_slot]["unread"]
        assert unread is None or isinstance(unread, bool), json.dumps(rows)[:800]


async def _assert_switched_off_refusal(resp) -> None:
    body = await resp.text()
    assert resp.status == 403, body
    assert json.loads(body).get("code") == "session_control_disabled", body


@pytest.mark.asyncio
async def test_a_switched_off_gateway_refuses_a_cron_key_opening_a_session(
    gateway_boot, integration_home: Path
) -> None:
    _switch_session_control_off(integration_home)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        slots_before = set(gw.state._slots)

        resp = await gw.post(
            "/api/chat/slots",
            {"name": "x"},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )

        await _assert_switched_off_refusal(resp)
        assert set(gw.state._slots) == slots_before


@pytest.mark.asyncio
async def test_a_switched_off_gateway_refuses_a_cron_key_seeding_a_session(
    gateway_boot, integration_home: Path
) -> None:
    _switch_session_control_off(integration_home)
    seed = "Seed from the switched-off cron."
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]

        resp = await gw.post(
            "/api/chat?ws=1",
            {"slot": key, "message": seed},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )

        await _assert_switched_off_refusal(resp)
        rows = list(gw.state._slots[key].messages)
        assert not any(
            r.get("role") == "user" and seed in str(r.get("content")) for r in rows
        ), json.dumps(rows)[:800]


@pytest.mark.asyncio
async def test_a_switched_off_gateway_still_lets_the_owner_open_a_session(
    gateway_boot, integration_home: Path
) -> None:
    _switch_session_control_off(integration_home)
    async with gateway_boot() as gw:
        made = await gw.post_json("/api/chat/slots", {"name": "Owner tab"})

        assert made["key"] in gw.state._slots


@pytest.mark.asyncio
async def test_a_switched_on_gateway_accepts_a_cron_key_on_both_routes(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)

        opened = await gw.post(
            "/api/chat/slots",
            {"name": "Nightly triage"},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )
        body = await opened.text()
        assert opened.status == 200, body
        key = json.loads(body)["key"]
        assert key in gw.state._slots

        seeded = await gw.post(
            "/api/chat?ws=1",
            {"slot": key, "message": "Triage tonight's queue."},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )
        body = await seeded.text()
        assert seeded.status == 200, body
        assert json.loads(body).get("ok") is True, body


@pytest.mark.asyncio
async def test_a_switched_off_gateway_refusal_reaches_a_script_context(
    gateway_boot, integration_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch_session_control_off(integration_home)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        slots_before = set(gw.state._slots)

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            with pytest.raises(RuntimeError, match="session_control_disabled"):
                await asyncio.to_thread(ctx.open_session, "Nightly triage")

        assert set(gw.state._slots) == slots_before


@pytest.mark.asyncio
async def test_a_cron_key_opens_a_slot_labelled_cron_created(gateway_boot) -> None:
    from kiro_crew.dashboard.state import SlotOrigin

    async with gateway_boot() as gw:
        _register_script_job(gw)

        opened = await gw.post(
            "/api/chat/slots",
            {"name": "Nightly triage"},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )
        body = await opened.text()
        assert opened.status == 200, body
        key = json.loads(body)["key"]
        slot = gw.state._slots[key]
        assert slot._origin == SlotOrigin.CRON
        assert slot._created_by == f"cron:{_JOB_ID}"

        # The label does not cost the cron its own slot: the seed still lands.
        seeded = await gw.post(
            "/api/chat?ws=1",
            {"slot": key, "message": "Triage tonight's queue."},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )
        body = await seeded.text()
        assert seeded.status == 200, body
        assert json.loads(body).get("ok") is True, body


@pytest.mark.asyncio
async def test_a_cron_key_seeding_a_new_name_opens_a_slot_labelled_cron_created(
    gateway_boot,
) -> None:
    from kiro_crew.dashboard.state import SlotOrigin

    async with gateway_boot() as gw:
        _register_script_job(gw)
        slots_before = set(gw.state._slots)
        assert "nightly-triage-fresh" not in slots_before

        seeded = await gw.post(
            "/api/chat?ws=1",
            {"slot": "nightly-triage-fresh", "message": "Triage tonight's queue."},
            auth=False,
            headers=gw.mcp_headers(f"cron:{_JOB_ID}"),
        )
        body = await seeded.text()
        assert seeded.status == 200, body
        (key,) = set(gw.state._slots) - slots_before
        slot = gw.state._slots[key]
        assert slot._origin == SlotOrigin.CRON
        assert slot._created_by == f"cron:{_JOB_ID}"


@pytest.mark.asyncio
async def test_an_owner_opened_slot_stays_user_origin(gateway_boot) -> None:
    from kiro_crew.dashboard.state import SlotOrigin

    async with gateway_boot() as gw:
        made = await gw.post_json("/api/chat/slots", {"name": "Owner tab"})

        slot = gw.state._slots[made["key"]]
        assert slot._origin == SlotOrigin.USER
        assert slot._created_by == ""


@pytest.mark.asyncio
async def test_a_script_context_opens_a_muted_session_and_the_owner_cannot(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            quiet = await asyncio.to_thread(ctx.open_session, "Quiet run", muted=True)
            loud = await asyncio.to_thread(ctx.open_session, "Loud run")
        refused = await gw.post("/api/chat/slots", {"name": "Owner tab", "muted": True})
        refused_body = await refused.text()

        assert (gw.state._slots[quiet].muted, gw.state._slots[loud].muted) == (True, False)
        assert refused.status == 403, refused_body
        assert json.loads(refused_body).get("code") == "muted_not_allowed"
        assert "owner-tab" not in gw.state._slots


_OTHER_JOB_ID = "weekly-digest"


async def _cron_post(gw, path: str, body: dict, job_id: str = _JOB_ID):
    """POST *body* as the script job *job_id*, with its own credential only."""
    return await gw.post(path, body, auth=False, headers=gw.mcp_headers(f"cron:{job_id}"))


async def _cron_opens(gw, name: str, job_id: str = _JOB_ID) -> str:
    """Open a slot as the script job *job_id* and return its key."""
    resp = await _cron_post(gw, "/api/chat/slots", {"name": name}, job_id)
    body = await resp.text()
    assert resp.status == 200, body
    return json.loads(body)["key"]


async def _assert_not_creator_refusal(resp) -> None:
    body = await resp.text()
    assert resp.status == 403, body
    assert json.loads(body).get("code") == "not_creator", body


async def _close_as_owner(gw, key: str) -> None:
    """Close *key* the way the owner closes a tab."""
    resp = await gw.delete(f"/api/chat/slots/{key}")
    body = await resp.text()
    assert resp.status == 200, body
    assert key not in gw.state._slots


async def _seed_and_settle(gw, key: str, message: str, job_id: str = "") -> None:
    """Seed *key* as the owner, or as *job_id*, and wait for the turn to end.

    A message-less slot leaves no transcript when it closes, so a test that
    needs a closed slot's metadata line seeds the slot first.
    """
    body = {"slot": key, "message": message}
    if job_id:
        resp = await _cron_post(gw, "/api/chat?ws=1", body, job_id)
    else:
        resp = await gw.post("/api/chat?ws=1", body)
    text = await resp.text()
    assert resp.status == 200, text
    slot = gw.state._slots[key]
    await async_wait_until(
        lambda: not slot.running, timeout=30, describe=lambda: f"slot {key!r} is still running"
    )


async def _persisted_meta(gw, key: str) -> dict:
    """The metadata line the gateway persisted for slot *key*, read off the loop."""
    from kiro_crew.dashboard.chat_utils import slot_transcript_key

    log = gw.state.conversation_log
    transcript = slot_transcript_key(key)
    assert await asyncio.to_thread(log.has_log, transcript), transcript
    return await asyncio.to_thread(log.get_metadata, transcript)


@pytest.mark.asyncio
async def test_a_cron_key_cannot_seed_the_owners_slot(gateway_boot) -> None:
    seed = "Seed aimed at the owner's tab."
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]
        slot = gw.state._slots[key]
        rows_before = list(slot.messages)
        queue_before = list(slot._queue)

        resp = await _cron_post(gw, "/api/chat?ws=1", {"slot": key, "message": seed})

        await _assert_not_creator_refusal(resp)
        assert gw.state._slots[key] is slot
        assert list(slot.messages) == rows_before
        assert list(slot._queue) == queue_before
        assert slot.task is None and not slot.running


@pytest.mark.asyncio
async def test_a_cron_key_cannot_seed_another_jobs_slot(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        _register_script_job(gw, _OTHER_JOB_ID)
        key = await _cron_opens(gw, "Nightly triage")
        rows_before = list(gw.state._slots[key].messages)

        resp = await _cron_post(
            gw, "/api/chat?ws=1", {"slot": key, "message": "Not my job's tab."}, _OTHER_JOB_ID
        )

        await _assert_not_creator_refusal(resp)
        assert gw.state._slots[key]._created_by == f"cron:{_JOB_ID}"
        assert list(gw.state._slots[key].messages) == rows_before


@pytest.mark.asyncio
async def test_a_cron_key_reaches_its_own_slot_from_an_earlier_run(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = await _cron_opens(gw, "Nightly triage")
        await _seed_and_settle(gw, key, "Triage tonight's queue.", _JOB_ID)
        await _close_as_owner(gw, key)
        meta = await _persisted_meta(gw, key)
        assert meta.get("created_by") == f"cron:{_JOB_ID}", meta

        resp = await _cron_post(
            gw, "/api/chat?ws=1", {"slot": key, "message": "Pick up where the last run stopped."}
        )

        body = await resp.text()
        assert resp.status == 200, body
        assert json.loads(body).get("ok") is True, body
        assert gw.state._slots[key]._created_by == f"cron:{_JOB_ID}"


@pytest.mark.asyncio
async def test_the_owner_can_seed_a_cron_opened_slot(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = await _cron_opens(gw, "Nightly triage")

        resp = await gw.post("/api/chat?ws=1", {"slot": key, "message": "Owner follow-up."})

        body = await resp.text()
        assert resp.status == 200, body
        assert json.loads(body).get("ok") is True, body


@pytest.mark.asyncio
async def test_a_switched_off_gateway_still_lets_the_owner_seed_a_cron_slot(
    gateway_boot, integration_home: Path
) -> None:
    from kiro_crew.dashboard.state import SlotOrigin

    _switch_session_control_off(integration_home)
    async with gateway_boot() as gw:
        # The switch refuses the cron on both routes, so the cron-created slot is
        # placed the way a run before the switch was turned off left it.
        slot = gw.state.get_or_create_slot("nightly-triage", origin=SlotOrigin.CRON)
        slot._created_by = f"cron:{_JOB_ID}"

        resp = await gw.post("/api/chat?ws=1", {"slot": slot.key, "message": "Owner follow-up."})

        body = await resp.text()
        assert resp.status == 200, body
        assert json.loads(body).get("ok") is True, body


@pytest.mark.asyncio
async def test_a_cron_key_cannot_reopen_the_owners_slot_by_name(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]

        refused = await _cron_post(gw, "/api/chat/slots", {"name": key})
        await _assert_not_creator_refusal(refused)
        assert gw.state._slots[key]._created_by == ""

        fresh = await _cron_post(gw, "/api/chat/slots", {"name": "Nightly triage"})
        body = await fresh.text()
        assert fresh.status == 200, body
        assert gw.state._slots[json.loads(body)["key"]]._created_by == f"cron:{_JOB_ID}"


@pytest.mark.asyncio
async def test_a_cron_key_cannot_mint_a_closed_owner_slot_by_name(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner archive"}))["key"]
        await _seed_and_settle(gw, key, "Owner notes.")
        await _close_as_owner(gw, key)
        meta = await _persisted_meta(gw, key)
        assert not meta.get("created_by"), meta

        resp = await _cron_post(gw, "/api/chat/slots", {"name": key})

        await _assert_not_creator_refusal(resp)
        assert key not in gw.state._slots


# ── the approval mode of a cron-opened session ──
#
# ``ScriptContext.set_session_mode`` posts to ``POST /api/chat/mode``. A caller
# that presents a ``cron:`` key sets ``trust`` or ``trust_reads`` on a slot that
# same job created, and nothing else: ``yolo`` and ``normal`` are refused before
# governance or the safety override is consulted, the owner's slot and another
# job's slot are refused by the creator fence, and the switch refuses the route
# as it refuses the other two. The owner keeps every mode on every slot.


async def _cron_sets_mode(gw, key: str, mode: str, job_id: str = _JOB_ID):
    return await _cron_post(gw, "/api/chat/mode", {"slot": key, "mode": mode}, job_id)


async def _owner_sets_mode(gw, key: str, mode: str) -> None:
    resp = await gw.post("/api/chat/mode", {"slot": key, "mode": mode})
    body = await resp.text()
    assert resp.status == 200, body
    assert json.loads(body) == {"ok": True, "mode": mode}, body


def _cron_slot_without_the_routes(gw, key: str, job_id: str = _JOB_ID):
    """A slot the cron owns, minted directly: for a gateway whose switch is off."""
    from kiro_crew.dashboard.state import SlotOrigin

    slot = gw.state.get_or_create_slot(key, origin=SlotOrigin.CRON)
    slot._created_by = f"cron:{job_id}"
    return slot


def _posture(slot) -> tuple[bool, bool]:
    """``(_trust, _trust_reads)``: the per-slot grant the approval flow consults.

    The session approval policy is not asserted here: ``set_approval_policy``
    is a no-op for a slot whose ACP session has not started, which is every slot
    these tests open and never run a turn on.
    """
    return bool(getattr(slot, "_trust", False)), bool(getattr(slot, "_trust_reads", False))


async def _audit_rows(gw, *, operation_prefix: str) -> list[dict]:
    """SEL access rows whose operation starts with *operation_prefix*, newest first."""
    from kiro_crew.sel import sel

    rows = await asyncio.to_thread(sel().recent, 200)
    return [
        r
        for r in rows
        if r.get("event_type") == "api_access"
        and str(r.get("operation", "")).startswith(operation_prefix)
    ]


@pytest.mark.asyncio
async def test_a_script_context_sets_trust_and_trust_reads_on_its_own_session(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.safety_override import safety_override

    async with gateway_boot() as gw:
        _register_script_job(gw)

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            key = await asyncio.to_thread(ctx.open_session, "Nightly triage")
            slot = gw.state._slots[key]
            assert _posture(slot) == (False, False)

            receipt = await asyncio.to_thread(ctx.set_session_mode, key, "trust")
            assert receipt == {"ok": True, "mode": "trust"}, json.dumps(receipt)[:300]
            assert _posture(slot) == (True, False)

            receipt = await asyncio.to_thread(ctx.set_session_mode, key, "trust_reads")
            assert receipt == {"ok": True, "mode": "trust_reads"}, json.dumps(receipt)[:300]
            assert _posture(slot) == (False, True)

        # A slot-scoped grant is per slot: the process-global override stays off.
        assert safety_override().is_active() is False
        # Both calls are on the record, under the job's own key, naming the slot.
        rows = await _audit_rows(gw, operation_prefix="mode_change:")
        ops = [(r["operation"], r["caller_identity"], r["resources"]) for r in rows]
        assert ("mode_change:trust", f"cron:{_JOB_ID}", key) in ops, ops
        assert ("mode_change:trust_reads", f"cron:{_JOB_ID}", key) in ops, ops


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "normal"])
async def test_a_script_context_is_refused_every_other_mode(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from kiro_crew.safety_override import safety_override

    async with gateway_boot() as gw:
        _register_script_job(gw)

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            key = await asyncio.to_thread(ctx.open_session, "Nightly triage")
            await asyncio.to_thread(ctx.set_session_mode, key, "trust")
            slot = gw.state._slots[key]
            assert _posture(slot) == (True, False)

            with pytest.raises(RuntimeError, match="mode_not_allowed"):
                await asyncio.to_thread(ctx.set_session_mode, key, mode)

        # Refused before anything moved: the grant it held, the policy, the override.
        assert _posture(slot) == (True, False)
        assert safety_override().is_active() is False
        rows = await _audit_rows(gw, operation_prefix="chat.control")
        denials = [r for r in rows if r.get("error") == "mode_not_allowed"]
        assert denials, [(r["operation"], r["error"]) for r in rows]
        assert f"slot={key}" in denials[0]["resources"], denials[0]
        assert f"mode={mode!r}" in denials[0]["resources"], denials[0]


@pytest.mark.asyncio
async def test_a_cron_key_cannot_set_the_mode_of_the_owners_slot(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]

        resp = await _cron_sets_mode(gw, key, "trust")

        await _assert_not_creator_refusal(resp)
        assert _posture(gw.state._slots[key]) == (False, False)


@pytest.mark.asyncio
async def test_a_cron_key_cannot_set_the_mode_of_another_jobs_slot(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        _register_script_job(gw, _OTHER_JOB_ID)
        theirs = await _cron_opens(gw, "Weekly digest", _OTHER_JOB_ID)

        resp = await _cron_sets_mode(gw, theirs, "trust_reads")

        await _assert_not_creator_refusal(resp)
        assert _posture(gw.state._slots[theirs]) == (False, False)


@pytest.mark.asyncio
async def test_a_cron_key_must_name_the_slot(gateway_boot) -> None:
    """The owner's all-slots request is not a cron's to make."""
    async with gateway_boot() as gw:
        _register_script_job(gw)
        mine = await _cron_opens(gw, "Nightly triage")
        owner = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]

        resp = await _cron_post(gw, "/api/chat/mode", {"mode": "trust"})

        body = await resp.text()
        assert resp.status == 400, body
        assert json.loads(body).get("code") == "slot_required", body
        assert _posture(gw.state._slots[mine]) == (False, False)
        assert _posture(gw.state._slots[owner]) == (False, False)


@pytest.mark.asyncio
async def test_a_switched_off_gateway_refuses_a_cron_key_setting_a_mode(
    gateway_boot, integration_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch_session_control_off(integration_home)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        slot = _cron_slot_without_the_routes(gw, "nightly-triage")

        resp = await _cron_sets_mode(gw, slot.key, "trust")
        await _assert_switched_off_refusal(resp)
        assert _posture(slot) == (False, False)

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            with pytest.raises(RuntimeError, match="session_control_disabled"):
                await asyncio.to_thread(ctx.set_session_mode, slot.key, "trust")
        assert _posture(slot) == (False, False)

        # The switch binds the cron, not the owner, who still sets the cron's slot.
        await _owner_sets_mode(gw, slot.key, "trust")
        assert _posture(slot) == (True, False)


@pytest.mark.asyncio
async def test_the_owner_still_sets_and_clears_the_mode_of_a_cron_opened_slot(
    gateway_boot,
) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = await _cron_opens(gw, "Nightly triage")
        slot = gw.state._slots[key]

        await _owner_sets_mode(gw, key, "trust")
        assert _posture(slot) == (True, False)

        await _owner_sets_mode(gw, key, "trust_reads")
        assert _posture(slot) == (False, True)

        await _owner_sets_mode(gw, key, "normal")
        assert _posture(slot) == (False, False)


async def _cron_resets(gw, key: str, job_id: str = _JOB_ID):
    return await _cron_post(
        gw, f"/api/chat/slots/{key}/reset-conversation", {"replay": False}, job_id
    )


@pytest.mark.asyncio
async def test_a_cron_key_cannot_reset_the_owners_slot(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]

        await _assert_not_creator_refusal(await _cron_resets(gw, key))

        # The owner still resets its own tab.
        resp = await gw.post(f"/api/chat/slots/{key}/reset-conversation", {"replay": False})
        body = await resp.text()
        assert resp.status == 200, body


@pytest.mark.asyncio
async def test_a_cron_key_resets_only_its_own_slot(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        _register_script_job(gw, _OTHER_JOB_ID)
        key = await _cron_opens(gw, "Nightly triage")

        await _assert_not_creator_refusal(await _cron_resets(gw, key, _OTHER_JOB_ID))

        resp = await _cron_resets(gw, key)
        body = await resp.text()
        assert resp.status == 200, body
        assert json.loads(body).get("reset") is True, body


@pytest.mark.asyncio
async def test_a_switched_off_gateway_refuses_a_cron_key_resetting_a_session(
    gateway_boot, integration_home: Path
) -> None:
    _switch_session_control_off(integration_home)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]

        await _assert_switched_off_refusal(await _cron_resets(gw, key))


# ── closing a cron-opened session ──

#: Wakes of the reported job inside one ``session.timeout_secs`` window.
_SHIFT_RUNS = 3

#: Where the kernel places the script, and the code a slot it may not close answers.
#: ``sandbox`` is a scheduled script on Linux and macOS, judged first by the
#: sandboxed-caller checkpoint; ``host`` is Windows, or a script run outside the sandbox.
_PLACEMENTS = [("sandbox", "owner_only"), ("host", "not_creator")]


def _set_session_timeout(home: Path, secs: int) -> None:
    """Pin ``session.timeout_secs`` in the operator's override file, keeping the rest."""
    path = home / "config.local.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    doc.setdefault("session", {})["timeout_secs"] = secs
    path.write_text(json.dumps(doc), encoding="utf-8")


def _place_cron_calls(monkeypatch: pytest.MonkeyPatch, placement: str) -> None:
    """Answer the kernel placement read for this test's cron calls.

    This process cannot enter the script sandbox, so the placement is set at its one
    read, as ``test/test_sandboxed_internal_chat_caller.py`` sets it.
    """
    monkeypatch.setattr(
        "kiro_crew.dashboard.token_auth_sessionless._caller_on_host",
        lambda request: placement == "host",
    )


def _history_key(key: str) -> str:
    """The key History knows slot *key*'s transcript by."""
    from kiro_crew.dashboard.chat_utils import slot_transcript_key

    return slot_transcript_key(key)


async def _cron_closes(gw, key: str, job_id: str = _JOB_ID):
    """``DELETE /api/chat/slots/{key}`` as the script job *job_id*."""
    return await gw.delete(
        f"/api/chat/slots/{key}", auth=False, headers=gw.mcp_headers(f"cron:{job_id}")
    )


async def _shift_run(
    gw, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: int, *, close: bool
) -> tuple[str, str, object]:
    """One wake of the reported script, with its own context as each run has.

    Opens a session, seeds it, waits for the turn to end and, with *close*, closes
    it. Returns the slot key, its session key and the provider that ran the turn.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key

    with _script_context(gw, tmp_path, monkeypatch) as ctx:
        key = await asyncio.to_thread(ctx.open_session, f"On-shift check {run}")
        await asyncio.to_thread(ctx.send_to_session, key, f"On-shift check {run}.")
        slot = gw.state._slots[key]
        await async_wait_until(
            lambda: not slot.running, describe=lambda: f"run {run} is still running"
        )
        session_key = effective_session_key(slot)
        provider = gw.state.sessions.get_provider(session_key)
        # The idle session keeps its agent process: this is what piles up.
        assert provider is not None and provider.is_alive(), session_key
        if close:
            assert await asyncio.to_thread(ctx.close_session, key) == {"ok": True}
    return key, session_key, provider


async def _assert_closed_into_history(gw, key: str, session_key: str, provider: object) -> None:
    """The slot is gone, its agent process ended, and History holds the transcript."""
    assert key not in gw.state._slots
    assert not gw.state.sessions.has_session(session_key)
    await async_wait_until(
        lambda: not provider.is_alive(),  # type: ignore[attr-defined]
        describe=lambda: f"the agent process of {key!r} is still alive",
    )
    meta = await _persisted_meta(gw, key)
    assert meta.get("closed") is True, meta
    assert meta.get("created_by") == f"cron:{_JOB_ID}", meta


@pytest.mark.asyncio
@pytest.mark.parametrize("placement", [p for p, _ in _PLACEMENTS])
async def test_a_15_minute_script_cron_that_closes_its_sessions_leaves_none_idle(
    gateway_boot,
    integration_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    placement: str,
) -> None:
    """The reported setup: a script job every 15 minutes, ``session.timeout_secs`` 3600.

    Each wake opens a session. Without a close, every wake inside the hour leaves its
    session open with an idle agent process. With ``ctx.close_session`` none is left
    and each one is in History, where the owner can reopen it.

    ``sandbox`` is where a scheduled script runs on Linux and macOS: there the close
    also needs the checkpoint to admit a cron on a slot it opened. ``host`` does not.
    """
    _set_session_timeout(integration_home, 3600)
    _place_cron_calls(monkeypatch, placement)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        gw.state.crons._jobs[-1].schedule.every_secs = 900
        cron_key = f"cron:{_JOB_ID}"

        def _open_cron_slots() -> set[str]:
            return {k for k, s in gw.state._slots.items() if s._created_by == cron_key}

        # A script that never closes: one idle session, and one agent process, per wake.
        left = [
            await _shift_run(gw, tmp_path, monkeypatch, run, close=False)
            for run in range(_SHIFT_RUNS)
        ]
        assert _open_cron_slots() == {key for key, _, _ in left}
        assert all(gw.state.sessions.has_session(session) for _, session, _ in left)
        assert all(provider.is_alive() for _, _, provider in left)  # type: ignore[attr-defined]

        # The same script calling close once its turn ended: none of its own is left.
        closed = [
            await _shift_run(gw, tmp_path, monkeypatch, _SHIFT_RUNS + run, close=True)
            for run in range(_SHIFT_RUNS)
        ]
        assert _open_cron_slots() == {key for key, _, _ in left}
        for key, session_key, provider in closed:
            await _assert_closed_into_history(gw, key, session_key, provider)

        # Archived, not deleted: History lists each one and the owner reopens it.
        listed = [s["key"] for s in (await gw.get_json("/api/sessions"))["sessions"]]
        for key, _, _ in closed:
            assert any(key in entry for entry in listed), (key, listed)
        history_key = _history_key(closed[0][0])
        resumed = await gw.post_json(
            f"/api/chat/slots/{history_key}/resume",
            {"name": history_key, "key": history_key, "title": history_key},
        )
        assert resumed["ok"] is True, resumed
        assert f"On-shift check {_SHIFT_RUNS}." in [m["content"] for m in resumed["messages"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("placement", "code"), _PLACEMENTS)
async def test_a_cron_key_cannot_close_the_owners_slot(
    gateway_boot, monkeypatch: pytest.MonkeyPatch, placement: str, code: str
) -> None:
    _place_cron_calls(monkeypatch, placement)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = (await gw.post_json("/api/chat/slots", {"name": "Owner tab"}))["key"]
        await _seed_and_settle(gw, key, "Owner notes.")
        slot = gw.state._slots[key]
        rows_before = list(slot.messages)

        resp = await _cron_closes(gw, key)

        body = await resp.text()
        assert resp.status == 403, body
        assert json.loads(body).get("code") == code, body
        assert gw.state._slots[key] is slot
        assert list(slot.messages) == rows_before
        assert not (await _persisted_meta(gw, key)).get("closed")


@pytest.mark.asyncio
@pytest.mark.parametrize(("placement", "code"), _PLACEMENTS)
async def test_a_cron_key_cannot_close_another_jobs_slot(
    gateway_boot, monkeypatch: pytest.MonkeyPatch, placement: str, code: str
) -> None:
    _place_cron_calls(monkeypatch, placement)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        _register_script_job(gw, _OTHER_JOB_ID)
        key = await _cron_opens(gw, "Nightly triage")
        slot = gw.state._slots[key]

        resp = await _cron_closes(gw, key, _OTHER_JOB_ID)

        body = await resp.text()
        assert resp.status == 403, body
        assert json.loads(body).get("code") == code, body
        assert gw.state._slots[key] is slot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("placement", "status", "code"),
    [("sandbox", 403, "owner_only"), ("host", 404, "slot_not_found")],
)
async def test_a_second_close_is_refused_and_changes_nothing(
    gateway_boot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    placement: str,
    status: int,
    code: str,
) -> None:
    _place_cron_calls(monkeypatch, placement)
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key, session_key, provider = await _shift_run(gw, tmp_path, monkeypatch, 0, close=True)
        await _assert_closed_into_history(gw, key, session_key, provider)
        closed_at = (await _persisted_meta(gw, key)).get("closed_at")

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            with pytest.raises(RuntimeError, match=rf"HTTP {status}.*{code}"):
                await asyncio.to_thread(ctx.close_session, key)

        assert key not in gw.state._slots
        assert (await _persisted_meta(gw, key)).get("closed_at") == closed_at


@pytest.mark.asyncio
async def test_a_close_stops_a_turn_that_is_still_running(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab's ✕ on a busy session: the turn is stopped and what it wrote is kept."""
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.testing.fake_acp_backend import SLOW_TRIGGER

    async with gateway_boot() as gw:
        _register_script_job(gw)
        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            key = await asyncio.to_thread(ctx.open_session, "On-shift check")
            await asyncio.to_thread(ctx.send_to_session, key, f"{SLOW_TRIGGER} On-shift check.")
            slot = gw.state._slots[key]
            await async_wait_until(
                lambda: slot.running and gw.state.sessions.has_session(effective_session_key(slot)),
                describe=lambda: "the slow turn never started",
            )
            session_key = effective_session_key(slot)
            provider = gw.state.sessions.get_provider(session_key)

            assert await asyncio.to_thread(ctx.close_session, key) == {"ok": True}

        await _assert_closed_into_history(gw, key, session_key, provider)
        await async_wait_until(
            lambda: not slot.running, describe=lambda: "the stopped turn kept running"
        )
        rows = await gw.get_json(f"/api/sessions/{_history_key(key)}")
        assert any(SLOW_TRIGGER in str(r.get("content")) for r in rows), rows


@pytest.mark.asyncio
async def test_a_close_archives_a_session_the_owner_took_over(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's follow-up in a cron-opened session is archived with it, not lost."""
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key, session_key, provider = await _shift_run(gw, tmp_path, monkeypatch, 0, close=False)
        await _seed_and_settle(gw, key, "Owner follow-up.")

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            assert await asyncio.to_thread(ctx.close_session, key) == {"ok": True}

        await _assert_closed_into_history(gw, key, session_key, provider)
        history_key = _history_key(key)
        resumed = await gw.post_json(
            f"/api/chat/slots/{history_key}/resume",
            {"name": history_key, "key": history_key, "title": history_key},
        )
        assert "Owner follow-up." in [m["content"] for m in resumed["messages"]], resumed


@pytest.mark.asyncio
async def test_a_later_run_closes_a_session_a_crashed_run_left_open(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that raises before its close leaves the session as today; the next run closes it."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    async with gateway_boot() as gw:
        _register_script_job(gw)
        with pytest.raises(RuntimeError, match="the script crashed"):
            with _script_context(gw, tmp_path, monkeypatch) as ctx:
                key = await asyncio.to_thread(ctx.open_session, "On-shift check")
                await _seed_and_settle(gw, key, "On-shift check.", _JOB_ID)
                raise RuntimeError("the script crashed")
        session_key = effective_session_key(gw.state._slots[key])
        provider = gw.state.sessions.get_provider(session_key)
        assert provider is not None and provider.is_alive()

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            # The same name returns the open session, which is how a later run finds it.
            assert await asyncio.to_thread(ctx.open_session, "On-shift check") == key
            assert await asyncio.to_thread(ctx.close_session, key) == {"ok": True}

        await _assert_closed_into_history(gw, key, session_key, provider)


@pytest.mark.asyncio
async def test_a_cron_closes_its_session_after_a_gateway_restart(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart between the open and the close keeps the session the job's to close."""
    async with gateway_boot() as gw:
        _register_script_job(gw)
        key = await _cron_opens(gw, "On-shift check")
        await _seed_and_settle(gw, key, "On-shift check.", _JOB_ID)

        await gw.restart()
        _register_script_job(gw)
        # The gateway answers before every saved chat is back; this one comes in its turn.
        await async_wait_until(lambda: key in gw.state._slots)
        assert gw.state._slots[key]._created_by == f"cron:{_JOB_ID}"

        with _script_context(gw, tmp_path, monkeypatch) as ctx:
            assert await asyncio.to_thread(ctx.close_session, key) == {"ok": True}

        assert key not in gw.state._slots
        meta = await _persisted_meta(gw, key)
        assert meta.get("closed") is True, meta


# ── the session-control switch and a cron's own slot ──

#: The own-slot routes of ``sandboxed_internal_caller.OWN_SLOT_ROUTES``, as
#: ``(method, path after the slot, body, the handler's own answer)``. The fork
#: handler answers an empty chat with its own ``no_messages_to_fork``, which a
#: caller only reaches once the checkpoint has admitted it.
_OWN_SLOT_ROUTES = [
    ("POST", "/project", {"project": ""}, (200, None)),
    ("POST", "/workspace", {"workspace": "default"}, (200, None)),
    ("POST", "/agent", {"agent": "kirocrew"}, (200, None)),
    ("POST", "/fork", {}, (400, "no_messages_to_fork")),
    ("POST", "/stop", {}, (200, None)),
    ("POST", "/interrupt", {}, (200, None)),
    # No side panel is open on the cron's slot: the handler's own answer.
    ("POST", "/side/stop", {}, (409, "side_not_open")),
    ("POST", "/context", {"content": "Shift report filed."}, (200, None)),
    ("POST", "/note", {"content": "Shift report filed."}, (200, None)),
    ("DELETE", "", None, (200, None)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "suffix", "body", "answer"),
    _OWN_SLOT_ROUTES,
    ids=[
        "project",
        "workspace",
        "agent",
        "fork",
        "stop",
        "interrupt",
        "side-stop",
        "context",
        "note",
        "close",
    ],
)
async def test_a_switched_off_gateway_still_admits_a_sandboxed_cron_on_its_own_slot(
    gateway_boot,
    integration_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    suffix: str,
    body: dict | None,
    answer: tuple[int, str | None],
) -> None:
    """With ``agent.session_control`` off the own-slot routes still admit a cron
    on a slot it opened, while opening a chat and sending a turn stay refused."""
    from kiro_crew.dashboard.state import SlotOrigin

    _switch_session_control_off(integration_home)
    _place_cron_calls(monkeypatch, "sandbox")
    async with gateway_boot() as gw:
        _register_script_job(gw)
        # The switch refuses the cron's open, so its slot is placed the way a run
        # before the switch was turned off left it.
        slot = gw.state.get_or_create_slot("nightly-triage", origin=SlotOrigin.CRON)
        slot._created_by = f"cron:{_JOB_ID}"
        headers = gw.mcp_headers(f"cron:{_JOB_ID}")

        resp = await gw.request(
            method,
            f"/api/chat/slots/{slot.key}{suffix}",
            json_body=body,
            auth=False,
            headers=headers,
        )

        text = await resp.text()
        assert (resp.status, json.loads(text).get("code")) == answer, text
        await _assert_switched_off_refusal(
            await _cron_post(gw, "/api/chat/slots", {"name": "Another triage"})
        )
        await _assert_switched_off_refusal(
            await _cron_post(gw, "/api/chat?ws=1", {"slot": slot.key, "message": "Triage."})
        )


async def _held_turn(gw, key: str, token: str, job_id: str = ""):
    """Start a turn on *key*, as the owner or as *job_id*, that streams one chunk and
    then holds on *token* until it is stopped: no clock ends it under the test."""
    from kiro_crew.testing.fake_acp_backend import SLOW_CHUNK_TEXT, slow_hold_trigger

    body = {"slot": key, "message": f"{slow_hold_trigger(token)}\nOn-shift check."}
    if job_id:
        resp = await _cron_post(gw, "/api/chat?ws=1", body, job_id)
    else:
        resp = await gw.post("/api/chat?ws=1", body)
    text = await resp.text()
    assert resp.status == 200, text
    slot = gw.state._slots[key]
    await async_wait_until(
        lambda: slot.running and SLOW_CHUNK_TEXT.strip() in json.dumps(slot.messages),
        describe=lambda: f"the held turn on {token!r} never streamed its first chunk",
    )
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["stop", "interrupt"])
async def test_a_sandboxed_cron_stops_a_turn_on_its_own_slot_and_not_on_the_owners(
    gateway_boot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    """Stop and Interrupt from a script's sandbox: refused on the owner's running chat,
    which runs on, and taken on a slot the job opened, whose turn ends."""
    from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV

    # Nothing releases the holds: each turn stays in flight until a Stop reaches it.
    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))
    _place_cron_calls(monkeypatch, "sandbox")
    async with gateway_boot() as gw:
        _register_script_job(gw)
        resp = await gw.post("/api/chat/slots", {"name": "Owner chat"})
        text = await resp.text()
        assert resp.status == 200, text
        owners = await _held_turn(gw, json.loads(text)["key"], "owners")
        own = await _held_turn(gw, await _cron_opens(gw, "On-shift check"), "own", _JOB_ID)
        if verb == "interrupt":
            # Interrupt runs the next queued message, so each chat has one waiting.
            for slot, sender in ((owners, ""), (own, _JOB_ID)):
                body = {"slot": slot.key, "message": "Next."}
                queued = await (
                    _cron_post(gw, "/api/chat?ws=1", body, sender)
                    if sender
                    else gw.post("/api/chat?ws=1", body)
                )
                assert queued.status == 200, await queued.text()
                await async_wait_until(
                    lambda slot=slot: bool(slot._queue), describe=lambda: "nothing was queued"
                )
        owners_turn, own_turn = owners.task, own.task

        for _ in range(2):  # a second Stop is the one that hard-kills
            refused = await _cron_post(gw, f"/api/chat/slots/{owners.key}/{verb}", {})
            text = await refused.text()
            assert (refused.status, json.loads(text).get("code")) == (403, "owner_only"), text
        taken = await _cron_post(gw, f"/api/chat/slots/{own.key}/{verb}", {})
        text = await taken.text()
        assert (taken.status, json.loads(text).get("ok")) == (200, True), text

        await async_wait_until(own_turn.done, describe=lambda: "the job's own turn ran on")
        assert not owners_turn.done() and owners._stop_state == "idle"
        assert len(owners._queue) == (1 if verb == "interrupt" else 0)
        # The owner's Stop still works on both.
        for key in (owners.key, own.key):
            resp = await gw.post(f"/api/chat/slots/{key}/stop?force=true", {})
            assert resp.status == 200, await resp.text()
        await async_wait_until(owners_turn.done, describe=lambda: "the owner's turn ran on")


def _posted_lines(slot) -> tuple[list[str], list[str]]:
    """What *slot* holds of posted lines: its queued context and its visible note rows."""
    return (
        [entry["content"] for entry in slot._pending_context],
        [row["content"] for row in slot.messages if row.get("role") == "inject"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["note", "context"])
async def test_a_sandboxed_cron_writes_a_line_into_its_own_slot_and_not_into_the_owners(
    gateway_boot, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    """A note or a context line from a script's sandbox: refused on the owner's chat,
    which holds nothing of it, and taken on a slot the job opened. The owner's own
    line still lands in both."""
    _place_cron_calls(monkeypatch, "sandbox")
    line = "Shift report filed."
    async with gateway_boot() as gw:
        _register_script_job(gw)
        resp = await gw.post("/api/chat/slots", {"name": "Owner chat"})
        text = await resp.text()
        assert resp.status == 200, text
        owners = gw.state._slots[json.loads(text)["key"]]
        own = gw.state._slots[await _cron_opens(gw, "On-shift check")]

        refused = await _cron_post(gw, f"/api/chat/slots/{owners.key}/{verb}", {"content": line})
        text = await refused.text()
        assert (refused.status, json.loads(text).get("code")) == (403, "owner_only"), text
        assert _posted_lines(owners) == ([], [])
        taken = await _cron_post(gw, f"/api/chat/slots/{own.key}/{verb}", {"content": line})
        text = await taken.text()
        assert (taken.status, json.loads(text).get("ok")) == (200, True), text
        expected = ([line], [line] if verb == "note" else [])
        assert _posted_lines(own) == expected

        for slot, held in ((owners, expected), (own, tuple(lines * 2 for lines in expected))):
            resp = await gw.post(f"/api/chat/slots/{slot.key}/{verb}", {"content": line})
            assert resp.status == 200, await resp.text()
            assert _posted_lines(slot) == held


#: A second job, with the shape of a minted id, and the tab the gateway names for it.
_TAB_JOB_ID = "0badf00d"
_TAB_NAME = f"cron-{_TAB_JOB_ID}"
_TAB_JOB_RESULT = "Weekly digest: 3 open items."

#: Names the gateway gives its own tabs, in the spellings a request can carry.
_GATEWAY_TAB_NAMES = [
    _TAB_NAME,
    f"cron-{_TAB_JOB_ID}-1ee7c0de",
    f"Cron-{_TAB_JOB_ID.upper()}",
    f"dashboard:{_TAB_NAME}",
    "workflow-r1",
]


def _register_tab_job(gw):
    """Record the second job, one that gets a ``cron-<id>`` tab at its run start."""
    from kiro_crew.cron import CronJob

    job = CronJob(id=_TAB_JOB_ID, name="weekly digest", message="", script="digest.py:run")
    gw.state.crons._jobs.append(job)
    return job


async def _run_start_and_delivery(gw, job) -> None:
    """What the gateway does for *job*'s tab around one run: pre-create, then deliver."""
    from kiro_crew.dashboard import cron_inject

    await cron_inject.ensure_cron_slot(gw.state, job)
    cron_inject.inject_cron_result_to_dashboard(
        gw.state,
        job,
        _TAB_JOB_RESULT,
        history=await cron_inject.prefetch_cron_history(gw.state, job.id),
        dismissed=await cron_inject.prefetch_cron_dismissed(gw.state, job.id),
        stored_line=await cron_inject.stored_cron_line(gw.state, job.id),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _GATEWAY_TAB_NAMES)
async def test_a_cron_key_cannot_open_a_slot_under_a_gateway_tab_name(gateway_boot, name) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        _register_tab_job(gw)
        slots_before = set(gw.state._slots)

        resp = await _cron_post(gw, "/api/chat/slots", {"name": name})

        await _assert_not_creator_refusal(resp)
        assert set(gw.state._slots) == slots_before


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _GATEWAY_TAB_NAMES)
async def test_a_cron_key_cannot_seed_a_slot_under_a_gateway_tab_name(gateway_boot, name) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)
        _register_tab_job(gw)
        slots_before = set(gw.state._slots)

        resp = await _cron_post(gw, "/api/chat?ws=1", {"slot": name, "message": "Seed."})

        await _assert_not_creator_refusal(resp)
        assert set(gw.state._slots) == slots_before


@pytest.mark.asyncio
async def test_a_cron_key_still_opens_a_slot_whose_name_only_starts_like_cron(gateway_boot) -> None:
    async with gateway_boot() as gw:
        _register_script_job(gw)

        key = await _cron_opens(gw, "cronjob-notes")

        assert gw.state._slots[key]._created_by == f"cron:{_JOB_ID}"


@pytest.mark.asyncio
async def test_the_gateway_still_mints_a_jobs_tab_and_delivers_into_it(gateway_boot) -> None:
    async with gateway_boot() as gw:
        job = _register_tab_job(gw)

        await _run_start_and_delivery(gw, job)

        tab = gw.state._slots[_TAB_NAME]
        assert tab.linked_session_key == f"cron:{_TAB_JOB_ID}"
        assert _TAB_JOB_RESULT in json.dumps(tab.messages, default=str)


@pytest.mark.asyncio
async def test_a_jobs_tab_is_never_made_from_another_jobs_slot(gateway_boot) -> None:
    """A slot one job's script holds under another job's tab name stays that script's own
    session: the other job's run does not attach to it, so the script's mode change
    and its turn do not land in the other job's session."""
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.state import SlotOrigin

    async with gateway_boot() as gw:
        _register_script_job(gw)
        job = _register_tab_job(gw)
        # The create route refuses this name, so the slot is placed directly:
        # this checks the binder on its own, apart from admission.
        slot = gw.state.get_or_create_slot(_TAB_NAME, origin=SlotOrigin.CRON)
        slot._created_by = f"cron:{_JOB_ID}"

        await _run_start_and_delivery(gw, job)

        assert gw.state._slots[_TAB_NAME] is slot
        assert slot.linked_session_key == ""
        assert _TAB_JOB_RESULT not in json.dumps(slot.messages, default=str)

        resp = await _cron_sets_mode(gw, _TAB_NAME, "trust")
        assert resp.status == 200, await resp.text()
        await _seed_and_settle(gw, _TAB_NAME, "The dispatcher's own turn.", _JOB_ID)

        # Both landed on the script's own session, not on the other job's.
        assert effective_session_key(slot) == f"dashboard:{_TAB_NAME}"
        log = gw.state.conversation_log
        job_key = f"cron:{_TAB_JOB_ID}"
        job_rows = (
            await asyncio.to_thread(log.read_messages, job_key)
            if await asyncio.to_thread(log.has_log, job_key)
            else []
        )
        assert "The dispatcher's own turn." not in json.dumps(job_rows, default=str)
