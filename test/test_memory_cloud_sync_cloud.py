"""Memory cloud sync on the wire: Crew's own BFF call and what each answer means to a pass.

``apps.kiro_calls.call_kiro_as_crew`` sends an operation Crew's own code names, as the
signed-in person, with no app grant. ``memory_cloud_sync.cloud.CloudMemory`` sends the
memory operations through it and reads each failure as the kind a pass acts on. Both
run here against a local server that answers rpc-v2-cbor as the BFF does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.apps import kiro_calls
from kiro_crew.apps.rpc_cbor import cbor_decode, cbor_encode
from kiro_crew.auth.provider import NotAuthenticated
from kiro_crew.memory_cloud_sync import cloud
from kiro_crew.testing.synthetic_credentials import synth

TOKEN = synth(48, seed=11)
NAMESPACE = "CREW-GLOBAL"
OURS = {"crew.sync": "1", "crew.kind": "fact", "crew.id": "fact:user.tz"}


class Bff:
    """Answers each request from ``replies`` in turn, the last one repeating."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.replies: list[tuple[int, Any]] = [(200, {})]

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.seen.append(
            {
                "operation": request.match_info["op"],
                "headers": dict(request.headers),
                "input": cbor_decode(body) if body else None,
            }
        )
        status, payload = self.replies[min(len(self.seen), len(self.replies)) - 1]
        return web.Response(
            status=status,
            body=cbor_encode(payload),
            headers={"smithy-protocol": "rpc-v2-cbor", "content-type": "application/cbor"},
        )


class Provider:
    def __init__(self, signed_in: bool = True) -> None:
        self.signed_in = signed_in
        self.token = TOKEN

    async def current(self, *, rejected_access_token: str | None = None) -> Any:
        if not self.signed_in:
            raise NotAuthenticated("no stored Kiro credential")
        return SimpleNamespace(
            access_token=self.token,
            provider="Google",
            identity="social",
            profile_arn=None,
            auth_method=None,
        )


@pytest_asyncio.fixture
async def bff(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Bff, str]]:
    fake = Bff()
    app = web.Application()
    app.router.add_post("/service/{service}/operation/{op}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(kiro_calls, "resolve_proxy", lambda _url: None)
    try:
        yield fake, str(server.make_url("")).rstrip("/")
    finally:
        await server.close()


def _memory(origin: str, provider: Provider | None = None) -> cloud.CloudMemory:
    upstream = kiro_calls.KiroSignIn(
        provider=lambda: provider or Provider(), origins={"us-east-1": origin}
    )

    async def call(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await kiro_calls.call_kiro_as_crew(operation, payload, upstream=upstream)

    return cloud.CloudMemory(NAMESPACE, call)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("operation", ["PutMemory", "DeleteMemory", "GetMemory"])
async def test_upload_never_replays_a_refused_payload_under_the_next_login(
    bff, monkeypatch, status, operation
) -> None:
    fake, origin = bff
    provider = Provider()
    upstream = kiro_calls.KiroSignIn(provider=lambda: provider, origins={"us-east-1": origin})
    monkeypatch.setattr(kiro_calls, "KIRO_UPSTREAM", upstream)
    session = await cloud.UploadSession.from_login()
    namespace = "CREW-INSTANCES" if operation == "GetMemory" else NAMESPACE
    memory = cloud.CloudMemory(namespace, session.call)
    refused = "UnauthorizedException" if status == 401 else "ForbiddenException"
    fake.replies = [(status, _error(refused)), (200, {})]
    post = kiro_calls._post

    async def switch_during_post(url, body, signed):
        provider.token = synth(48, seed=12)
        return await post(url, body, signed)

    monkeypatch.setattr(kiro_calls, "_post", switch_during_post)

    async def send():
        if operation == "PutMemory":
            await memory.put({"namespace": NAMESPACE, "clientToken": "r", "content": "private A"})
        elif operation == "DeleteMemory":
            await memory.delete("r")
        else:
            await memory.registration("a" * 32)

    with pytest.raises(cloud.CloudError) as failed:
        await send()
    assert failed.value.kind == (cloud.KIND_SIGN_IN if status == 401 else cloud.KIND_FORBIDDEN)
    with pytest.raises(cloud.CloudError) as changed:
        await send()
    assert changed.value.kind == cloud.KIND_ACCOUNT_UNVERIFIED
    assert [r["headers"]["Authorization"] for r in fake.seen] == [f"Bearer {TOKEN}"]
    assert TOKEN not in repr(session) and TOKEN not in session.credential_pin


def _error(kind: str) -> dict[str, str]:
    return {"__type": f"com.example.portal#{kind}", "message": "refused"}


@pytest.mark.asyncio
async def test_crews_own_call_is_sent_as_the_person_with_no_app_grant(bff) -> None:
    fake, origin = bff
    fake.replies = [(200, {"memoryId": "crew-a-0", "revision": 1})]

    await _memory(origin).put({"namespace": NAMESPACE, "clientToken": "crew-a-0", "content": "x"})

    [seen] = fake.seen
    assert seen["operation"] == "PutMemory"
    assert seen["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert seen["headers"]["smithy-protocol"] == "rpc-v2-cbor"
    assert seen["input"] == {"namespace": NAMESPACE, "clientToken": "crew-a-0", "content": "x"}


@pytest.mark.asyncio
async def test_a_name_that_is_not_an_operation_is_never_sent(bff) -> None:
    fake, origin = bff
    upstream = kiro_calls.KiroSignIn(provider=Provider, origins={"us-east-1": origin})

    with pytest.raises(kiro_calls.KiroCallError) as refused:
        await kiro_calls.call_kiro_as_crew("../PutMemory", {}, upstream=upstream)

    assert refused.value.code == "unknown_operation" and fake.seen == []


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (403, "MemorySyncDisabledException", cloud.KIND_DISABLED),
        (403, "ForbiddenException", cloud.KIND_FORBIDDEN),
        (403, "AccountSuspendedException", cloud.KIND_FORBIDDEN),
        (409, "ConflictException", cloud.KIND_CONFLICT),
        (429, "ThrottlingException", cloud.KIND_THROTTLED),
        (400, "BadRequestException", cloud.KIND_INVALID),
        (503, "ServiceUnavailableException", cloud.KIND_UNAVAILABLE),
        (500, "InternalFailureException", cloud.KIND_UNAVAILABLE),
        (401, "UnauthorizedException", cloud.KIND_SIGN_IN),
    ],
)
@pytest.mark.asyncio
async def test_each_refusal_of_a_write_is_the_kind_a_pass_acts_on(bff, status, error, kind) -> None:
    fake, origin = bff
    fake.replies = [(status, _error(error))]

    with pytest.raises(cloud.CloudError) as failed:
        await _memory(origin).put({"namespace": NAMESPACE, "clientToken": "a", "content": "x"})

    assert failed.value.kind == kind
    assert len(fake.seen) == 1
    assert TOKEN not in str(failed.value) and "refused" not in str(failed.value)


@pytest.mark.asyncio
async def test_no_stored_sign_in_stops_before_anything_is_sent(bff) -> None:
    fake, origin = bff

    with pytest.raises(cloud.CloudError) as failed:
        await _memory(origin, Provider(signed_in=False)).list_changes(None)

    assert failed.value.kind == cloud.KIND_SIGN_IN and fake.seen == []
    assert cloud.KIND_SIGN_IN in cloud.STOPPING_KINDS


@pytest.mark.asyncio
async def test_deleting_a_record_the_cloud_does_not_hold_is_done(bff) -> None:
    fake, origin = bff
    fake.replies = [(404, _error("ResourceNotFoundException"))]

    await _memory(origin).delete("crew-a-0")

    assert fake.seen[0]["input"] == {"namespace": NAMESPACE, "memoryId": "crew-a-0"}


@pytest.mark.asyncio
async def test_a_record_is_live_only_while_the_cloud_returns_it(bff) -> None:
    fake, origin = bff
    fake.replies = [
        (200, {"memory": {"memoryId": "a"}}),
        (404, _error("ResourceNotFoundException")),
    ]
    memory = _memory(origin)

    assert await memory.is_live("a") is True
    assert await memory.is_live("a") is False


@pytest.mark.asyncio
async def test_a_namespace_nobody_wrote_to_lists_as_empty_with_no_cursor(bff) -> None:
    fake, origin = bff
    fake.replies = [(404, _error("ResourceNotFoundException"))]

    listing = await _memory(origin).list_changes(None)

    assert listing == cloud.Listing((), (), None)
    assert fake.seen[0]["input"] == {"namespace": NAMESPACE, "maxResults": cloud.LIST_PAGE_SIZE}


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (410, "MemoryVersionGoneException"),
        (404, "ResourceNotFoundException"),
        (400, "BadRequestException"),
    ],
)
@pytest.mark.asyncio
async def test_a_cursor_the_cloud_does_not_take_reads_as_gone(bff, status, error) -> None:
    fake, origin = bff
    fake.replies = [(status, _error(error))]

    with pytest.raises(cloud.CloudError) as failed:
        await _memory(origin).list_changes("v3")

    assert failed.value.kind == cloud.KIND_GONE
    assert fake.seen[0]["input"]["from"] == "v3"


@pytest.mark.asyncio
async def test_a_listing_follows_every_page_and_ends_at_the_target_version(bff) -> None:
    fake, origin = bff
    entry = {"memoryId": "crew-a-0", "content": "Pacific", "title": "user.tz", "metadata": OURS}
    fake.replies = [
        (
            200,
            {
                "namespace": NAMESPACE,
                "to": "v9",
                "nextToken": "page-2",
                "changes": [
                    {"type": "ADD", "memoryId": "crew-a-0", "changedAt": 5000, "memory": entry},
                    {
                        "type": "ADD",
                        "memoryId": "other",
                        "changedAt": 5000,
                        "memory": {"content": "x"},
                    },
                ],
            },
        ),
        (
            200,
            {
                "namespace": NAMESPACE,
                "to": "v9",
                "changes": [{"type": "REMOVE", "memoryId": "crew-b-0", "changedAt": 6000}],
            },
        ),
    ]

    listing = await _memory(origin).list_changes("v3")

    assert listing.cursor == "v9"
    assert listing.written == ("crew-a-0", "other") and listing.removed == ("crew-b-0",)
    assert [seen["input"].get("nextToken") for seen in fake.seen] == [None, "page-2"]
    assert all(seen["input"]["from"] == "v3" for seen in fake.seen)


@pytest.mark.asyncio
async def test_a_listing_that_never_ends_is_given_up_not_followed_forever(bff, monkeypatch) -> None:
    fake, origin = bff
    monkeypatch.setattr(cloud, "MAX_LIST_PAGES", 3)
    fake.replies = [(200, {"namespace": NAMESPACE, "to": "v9", "nextToken": "more", "changes": []})]

    with pytest.raises(cloud.CloudError) as failed:
        await _memory(origin).list_changes(None)

    assert failed.value.kind == cloud.KIND_UNAVAILABLE and len(fake.seen) == 3


@pytest.mark.asyncio
async def test_a_listing_page_without_a_target_version_is_not_taken(bff) -> None:
    fake, origin = bff
    fake.replies = [(200, {"namespace": NAMESPACE, "changes": []})]

    with pytest.raises(cloud.CloudError) as failed:
        await _memory(origin).list_changes(None)

    assert failed.value.kind == cloud.KIND_UNAVAILABLE
