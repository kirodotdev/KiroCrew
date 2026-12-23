"""Registered runners, server side: the runner HTTP API.

A runner is a machine the organization runs ``kirocrew server runner`` on
(:mod:`~kiro_crew.kirocrew_server.sandboxes.runner_agent`). It registers once, with a
one-time registration token an admin minted or a pool's enrollment token, gets its
own runner token (shown once, stored as a digest), and then long-polls
``POST /runner/v1/poll`` for work: a pool lease's ``lease_start``, ``lease_exec``,
``lease_save`` or ``lease_end`` (:mod:`~kiro_crew.kirocrew_server.pools.leases`). It
answers with ``POST /runner/v1/report``. The server runs no Kiro on a runner.

The work queue never holds a secret: a snapshot's key is read only when the runner
claims the work, and travels in that one poll answer (``secrets``) alone.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server.api_common import error_response
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import lease_cleanup, model
from kiro_crew.kirocrew_server.pools import runner_routes as pool_routes
from kiro_crew.kirocrew_server.pools import snapshots as pool_snapshots
from kiro_crew.kirocrew_server.pools.leases import LEASE_ACTIONS, LeaseService
from kiro_crew.kirocrew_server.sandboxes.base import short_detail
from kiro_crew.kirocrew_server.store import Runner, RunnerWork, StoreError
from kiro_crew.stream_capped_read import read_capped

#: The longest one poll waits for work before answering with none.
LONG_POLL_SECONDS = 25.0
#: The largest request body the runner API reads.
#: A report carries a lease command's output tail (64 KiB) for a few commands at once.
BODY_MAX_BYTES = 1024 * 1024
#: Polls one work item is handed to before a runner that keeps losing it fails it.
MAX_WORK_CLAIMS = 3

_LOST_WORK_DETAIL = "The runner took this work several times and never answered."

#: Work ids one poll may say are still running.
MAX_WORKING = 64
#: The longest output tail a runner may report for one lease command.
MAX_EXEC_OUTPUT = 65536
REGISTER_PATH = "/runner/v1/register"
POLL_PATH = "/runner/v1/poll"
REPORT_PATH = "/runner/v1/report"

_RUNNER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9._=-]{0,62}")
MAX_LABELS = 32
MAX_CAPACITY = 256


class RunnerQueue:
    """Wakes a runner's long poll the moment work is queued for it."""

    def __init__(self) -> None:
        self._events: dict[str, asyncio.Event] = {}

    def _event(self, runner_id: str) -> asyncio.Event:
        event = self._events.get(runner_id)
        if event is None:
            event = self._events[runner_id] = asyncio.Event()
        return event

    def notify(self, runner_id: str) -> None:
        self._event(runner_id).set()

    def arm(self, runner_id: str) -> None:
        """Forget earlier notifications: called just before the queue is read."""
        self._event(runner_id).clear()

    async def wait(self, runner_id: str, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._event(runner_id).wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return True


def _working(body: dict[str, Any]) -> list[int]:
    """The work ids a poll says are still running on the runner (a lease's commands)."""
    raw = body.get("working")
    if not isinstance(raw, list):
        return []
    return [i for i in raw[:MAX_WORKING] if isinstance(i, int) and not isinstance(i, bool)]


def _exec_outcome(payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """A ``lease_exec`` report's exit code and output, bounded; ``{}`` for other work."""
    exec_id = payload.get("exec_id")
    if not isinstance(exec_id, str):
        return {}
    code = result.get("exit_code")
    output = result.get("output")
    return {
        "exec_id": exec_id,
        "exit_code": code if isinstance(code, int) and not isinstance(code, bool) else None,
        "output": output[-MAX_EXEC_OUTPUT:] if isinstance(output, str) else "",
    }


# -- the runner API ---------------------------------------------------------------------


def _error(status: int, code: str, message: str) -> web.Response:
    return error_response(status, code, message)


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.response = _error(status, code, message)


async def _body(request: web.Request) -> dict[str, Any]:
    if (request.content_length or 0) > BODY_MAX_BYTES:
        raise _Refused(413, "too_large", "the request body is too large")
    raw = await read_capped(request.content, BODY_MAX_BYTES)
    if len(raw) > BODY_MAX_BYTES:
        raise _Refused(413, "too_large", "the request body is too large")
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Refused(400, "invalid_json", "the request body is not JSON") from None
    if not isinstance(data, dict):
        raise _Refused(400, "invalid_json", "the request body must be an object")
    return data


def _bearer(request: web.Request) -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def _labels(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_LABELS:
        raise _Refused(400, "invalid_labels", f"labels must be a list of at most {MAX_LABELS}")
    out = []
    for label in raw:
        value = label.strip().lower() if isinstance(label, str) else ""
        if not _LABEL_RE.fullmatch(value):
            raise _Refused(
                400, "invalid_labels", "a label is letters, digits, '.', '_', '=' or '-'"
            )
        out.append(value)
    return tuple(sorted(set(out)))


def _plain(raw: object, depth: int = 0) -> Any:
    """``raw`` limited to small plain JSON: what a runner says about itself."""
    if isinstance(raw, (bool, int, float)) or raw is None:
        return raw
    if isinstance(raw, str):
        return short_detail(raw)
    if depth >= 3:
        return None
    if isinstance(raw, list):
        return [_plain(v, depth + 1) for v in raw[:32]]
    if isinstance(raw, dict):
        return {short_detail(k)[:64]: _plain(v, depth + 1) for k, v in list(raw.items())[:32]}
    return None


class RunnerApi:
    """The three runner routes; see the module docstring."""

    def __init__(
        self, ctx: ServerContext, queue: RunnerQueue, leases: Optional[LeaseService] = None
    ) -> None:
        self.ctx = ctx
        self.queue = queue
        self.leases = leases
        self.long_poll_seconds = LONG_POLL_SECONDS

    def install(self, app: web.Application) -> None:
        app.router.add_post(REGISTER_PATH, self.register)
        app.router.add_post(POLL_PATH, self.poll)
        app.router.add_post(REPORT_PATH, self.report)

    async def _runner(self, request: web.Request) -> Runner:
        token = _bearer(request)
        store = self.ctx.store
        runner = await store.call(store.runner_for_token, token) if token else None
        if runner is not None and runner.owner_id:
            # A desktop runner acts for its member: it stops when they do.
            owner = await store.call(store.member, runner.owner_id)
            if owner is None or not owner.is_active:
                runner = None
        if runner is None:
            await store.call(store.bump_counter, "pcs_runner_auth_failures_total")
            raise _Refused(401, "unauthorized", "a valid runner token is required")
        return runner

    async def register(self, request: web.Request) -> web.StreamResponse:
        try:
            body = await _body(request)
            token = body.get("registration_token")
            enrollment = body.get("enrollment_token")
            name = body.get("name")
            capacity = body.get("capacity", 1)
            if isinstance(enrollment, str) and enrollment:
                token = enrollment
            elif not isinstance(token, str) or not token:
                raise _Refused(
                    400, "invalid_request", "registration_token or enrollment_token is required"
                )
            ephemeral = body.get("ephemeral", False)
            if not isinstance(ephemeral, bool):
                raise _Refused(400, "invalid_request", "ephemeral is true or false")
            if not isinstance(name, str) or not _RUNNER_NAME_RE.fullmatch(name):
                raise _Refused(
                    400, "invalid_name", "name is letters, digits, '.', '_' or '-' (64 at most)"
                )
            if (
                isinstance(capacity, bool)
                or not isinstance(capacity, int)
                or not 1 <= capacity <= MAX_CAPACITY
            ):
                raise _Refused(
                    400, "invalid_capacity", f"capacity is a whole number from 1 to {MAX_CAPACITY}"
                )
            labels = _labels(body.get("labels"))
            info = _plain(body.get("info")) if isinstance(body.get("info"), dict) else {}
        except _Refused as refused:
            return refused.response
        store = self.ctx.store
        if isinstance(enrollment, str) and enrollment:
            try:
                answer = await store.call(
                    pool_routes.enroll,
                    self.ctx,
                    enrollment,
                    name=name,
                    labels=labels,
                    capacity=capacity,
                    info={"agent": info},
                    facts=body.get("facts"),
                    ephemeral=ephemeral,
                )
            except StoreError as exc:
                self.ctx.audit("runner", "runner.register_refused", "", name=name)
                return _error(403, exc.code, str(exc))
            return web.json_response(answer, headers={"Cache-Control": "no-store"})
        try:
            runner, secret = await store.call(
                store.register_runner,
                token,
                name=name,
                labels=labels,
                capacity=capacity,
                info={"agent": info},
            )
        except StoreError as exc:
            self.ctx.audit("runner", "runner.register_refused", "", name=name)
            return _error(403, exc.code, str(exc))
        self.ctx.audit("runner", "runner.register", runner.id, name=runner.name)
        return web.json_response(
            {
                "runner_id": runner.id,
                "runner_token": secret,
                "labels": list(runner.labels),
                "capacity": runner.capacity,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def poll(self, request: web.Request) -> web.StreamResponse:
        started = self.ctx.clock()
        try:
            runner = await self._runner(request)
            body = await _body(request)
        except _Refused as refused:
            return refused.response
        await self._seen(runner, body)
        await self._reclaim(runner, started, _working(body))
        wait = body.get("wait", self.long_poll_seconds)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)):
            wait = self.long_poll_seconds
        wait = max(0.0, min(float(wait), self.long_poll_seconds))
        store = self.ctx.store
        self.queue.arm(runner.id)
        claimed = await store.call(store.claim_work, runner.id)
        if not claimed and wait > 0:
            if await self.queue.wait(runner.id, wait):
                claimed = await store.call(store.claim_work, runner.id)
        items = [await self._deliver(work) for work in claimed]
        fresh = await store.call(store.runner, runner.id) or runner
        hints = pool_routes.poll_hints(self.ctx, fresh)
        kept = lease_cleanup.listed(body)
        if fresh.pool_id and kept:
            stale = await store.call(lease_cleanup.stale, self.ctx, fresh, kept)
            if stale:
                hints["stale_leases"] = stale
        return web.json_response(
            {"work": items, **hints},
            headers={"Cache-Control": "no-store"},
        )

    async def report(self, request: web.Request) -> web.StreamResponse:
        try:
            runner = await self._runner(request)
            body = await _body(request)
        except _Refused as refused:
            return refused.response
        store = self.ctx.store
        results = body.get("results")
        finished = 0
        for result in results if isinstance(results, list) else []:
            if not isinstance(result, dict):
                continue
            work_id, ok = result.get("id"), result.get("ok")
            if (
                isinstance(work_id, bool)
                or not isinstance(work_id, int)
                or not isinstance(ok, bool)
            ):
                continue
            detail = short_detail(result.get("detail") or "")
            outcome = {"detail": detail} if detail else {}
            done = await store.call(store.finish_work, runner.id, work_id, ok, outcome)
            if done is None:
                continue
            finished += 1
            if done.action in LEASE_ACTIONS and self.leases is not None:
                await store.call(
                    self.leases.on_report,
                    runner.id,
                    done.lease_id,
                    done.action,
                    ok,
                    detail,
                    _exec_outcome(done.payload, result),
                )
        await self._seen(runner, body)
        return web.json_response({"finished": finished})

    async def _reclaim(self, runner: Runner, started: float, working: list[int]) -> None:
        """Requeue what the runner claimed before this poll and never reported.

        The runner agent reports every item of a poll before it polls again, so
        an item still claimed when the next poll starts was lost with its poll
        answer; left claimed, its lease would wait on it forever.
        """
        store = self.ctx.store
        failed = await store.call(
            store.reclaim_lost_work, runner.id, started, MAX_WORK_CLAIMS, working
        )
        for work in failed:
            self.ctx.audit(
                "runner:" + runner.id, "runner.work_lost", work.lease_id, work=work.action
            )
            if work.action in LEASE_ACTIONS and self.leases is not None:
                # Its lease waits on the answer, so it hears that none is coming.
                await store.call(
                    self.leases.on_report,
                    runner.id,
                    work.lease_id,
                    work.action,
                    False,
                    _LOST_WORK_DETAIL,
                    _exec_outcome(work.payload, {}),
                )

    async def _seen(self, runner: Runner, body: dict[str, Any]) -> None:
        store = self.ctx.store
        info: dict[str, Any] = dict(runner.info)
        if isinstance(body.get("info"), dict):
            info["agent"] = _plain(body["info"])
        await store.call(store.runner_seen, runner.id, info)
        # Every runner's facts: a pool matches leases on them, and the portal
        # recommends a runner's capacity from its CPU and memory.
        if isinstance(body.get("facts"), dict):
            facts = model.runner_facts(body["facts"])
            if facts != runner.facts:
                await store.call(store.set_runner_facts, runner.id, facts)

    async def _deliver(self, work: RunnerWork) -> dict[str, Any]:
        """The poll answer for one claimed item; a snapshot's key rides in it alone."""
        item: dict[str, Any] = {
            "id": work.id,
            "lease_id": work.lease_id,
            "action": work.action,
            "payload": work.payload,
        }
        if work.action in LEASE_ACTIONS:
            store = self.ctx.store
            keys = await store.call(pool_snapshots.secrets_for, self.ctx, dict(work.payload))
            if keys:
                item["secrets"] = keys
        return item
