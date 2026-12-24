"""A cloud sandbox pool in a whole server, against a provider held in memory."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional

from kirocrew_server_pool_helpers import World

from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.cloud_runners import EXTRA_KEY, CloudRunners
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import CloudSettings, Sandbox


class FakeProvider:
    """A provider holding sandboxes in memory; one per test, shared by every pool.

    A copy carries its source's metadata, as SPACE's does, unless ``untagged``.
    ``fork_answers`` are what the next asks for a copy raise, in order.
    """

    def __init__(self) -> None:
        self.boxes: dict[str, tuple[Sandbox, dict[str, str]]] = {}
        self.runs: list[tuple[str, str, dict[str, str]]] = []
        self.killed: list[str] = []
        self.keys: list[str] = []
        self.exit_code = 0
        #: Exit codes by a word of the command, over ``exit_code``.
        self.exits: dict[str, int] = {}
        self.untagged = False
        self.fork_answers: list[Exception] = []
        self.forks: list[tuple[str, str]] = []
        self.extended: list[str] = []
        #: The suspend and resume calls, in order, and the error the next ones raise.
        self.calls: list[tuple[str, str]] = []
        self.fails: dict[str, Exception] = {}
        #: Whether a connect that fails brings the sandbox back all the same.
        self.late = False
        #: Sandboxes that are there but that the provider says it does not have.
        self.denied: set[str] = set()
        self._copies: dict[str, str] = {}
        self._n = 0

    def __call__(self, _http: Any, _settings: CloudSettings, key: str) -> "FakeProvider":
        self.keys.append(key)
        return self

    async def list(self, metadata: dict[str, str]) -> list[Sandbox]:
        if "list" in self.fails:
            raise self.fails["list"]
        return [
            b for b, tags in self.boxes.values() if tags == metadata and b.id not in self.denied
        ]

    async def create(
        self, metadata: dict[str, str], timeout_seconds: int, now: float
    ) -> tuple[Sandbox, str, str]:
        self._n += 1
        box = Sandbox(id=f"sbx{self._n}", started_at=now, end_at=now + timeout_seconds)
        self.boxes[box.id] = (box, dict(metadata))
        return box, "e2b.app", "envd-token"

    async def access(self, sandbox_id: str) -> tuple[str, str]:
        if sandbox_id not in self.boxes:
            raise ProviderError("reading a sandbox: the provider answered 404", 404)
        return "e2b.app", "envd-" + sandbox_id

    async def fork(self, sandbox_id: str, timeout_seconds: int, request_key: str) -> str:
        self.forks.append((sandbox_id, request_key))
        if self.fork_answers:
            raise self.fork_answers.pop(0)
        if request_key not in self._copies:
            source, tags = self.boxes[sandbox_id]
            self._n += 1
            copy = replace(source, id=f"sbx{self._n}")
            self.boxes[copy.id] = (copy, {} if self.untagged else dict(tags))
            self._copies[request_key] = copy.id
        return self._copies[request_key]

    async def extend(self, sandbox_id: str, seconds: int) -> None:
        if sandbox_id in self.denied:
            raise ProviderError("no such sandbox", 404)
        self.extended.append(sandbox_id)

    async def kill(self, sandbox_id: str) -> None:
        self.killed.append(sandbox_id)
        self.boxes.pop(sandbox_id, None)

    def _call(self, name: str, sandbox_id: str, paused: Optional[bool] = None) -> None:
        self.calls.append((name, sandbox_id))
        if name in self.fails:
            raise self.fails[name]
        if sandbox_id not in self.boxes or sandbox_id in self.denied:
            raise ProviderError("no such sandbox", 404)
        if paused is not None:
            box, tags = self.boxes[sandbox_id]
            self.boxes[sandbox_id] = (replace(box, paused=paused), tags)

    async def pause(self, sandbox_id: str) -> None:
        self._call("pause", sandbox_id, True)

    async def keep_paused(self, sandbox_id: str, seconds: int) -> None:
        self._call("keep", sandbox_id)

    async def connect(self, sandbox_id: str, seconds: int) -> None:
        try:
            self._call("connect", sandbox_id, False)
        except ProviderError:
            if self.late:
                box, tags = self.boxes[sandbox_id]
                self.boxes[sandbox_id] = (replace(box, paused=False), tags)
            raise

    async def exists(self, sandbox_id: str) -> bool:
        return sandbox_id in self.boxes and sandbox_id not in self.denied

    async def run(
        self, sandbox_id: str, domain: str, access_token: str, command: str, env: dict[str, str]
    ) -> int:
        self.runs.append((sandbox_id, command, dict(env)))
        for word, code in self.exits.items():
            if word in command:
                return code
        return self.exit_code

    def ran(self, sandbox_id: str) -> list[str]:
        """What ran in a sandbox, by the verb that says it."""
        words = ("freeze", "thaw", "adopt", "--ephemeral")
        return [w for box, line, _env in self.runs if box == sandbox_id for w in words if w in line]


async def cloud_service(w: World, fake: FakeProvider) -> CloudRunners:
    service = w.ctx.extras[EXTRA_KEY]
    assert isinstance(service, CloudRunners)
    # The test drives each pass itself; the server's own loop would race it.
    await service.close()
    service.factory = fake
    return service


async def put_cloud(w: World, pool_id: str, **body: Any) -> tuple[int, Any]:
    status, answer, _ = await w.admin.request(
        "PUT", f"/api/v1/admin/pools/{pool_id}/cloud", json_body=body
    )
    return status, answer


def audit_rows(w: World, action: str) -> list[Any]:
    return [row for row in w.ctx.store.audit_entries(limit=500) if row.action == action]
