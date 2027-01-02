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
from memory_cloud_sync_helpers import sync_on_home  # noqa: F401 -- fixture

from kiro_crew.apps import kiro_calls
from kiro_crew.apps.rpc_cbor import cbor_decode, cbor_encode
from kiro_crew.auth.provider import NotAuthenticated
from kiro_crew.memory_cloud_sync import cloud
from kiro_crew.testing.synthetic_credentials import synth


@pytest.fixture(autouse=True)
def _the_owner_turned_sync_on(sync_on_home):  # noqa: F811 -- the imported fixture
    """Account memory sync is off by default; these tests are of a home that has it on."""


TOKEN = synth(48, seed=11)
RENEWED = synth(48, seed=12)
PROFILE = "arn:aws:codewhisperer:us-east-1:123456789012:profile/EXAMPLE"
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
    """The stored sign-in: ``token`` is its credential, the other fields are whose it is."""

    def __init__(self, signed_in: bool = True) -> None:
        self.signed_in = signed_in
        self.token = TOKEN
        self.generation = "gen-1"
        self.provider = "Google"
        self.profile_arn: str | None = None
        self.auth_method: str | None = None

    async def current(self, *, rejected_access_token: str | None = None) -> Any:
        if not self.signed_in:
            raise NotAuthenticated("no stored Kiro credential")
        return SimpleNamespace(
            access_token=self.token,
            provider=self.provider,
            identity="social",
            profile_arn=self.profile_arn,
            auth_method=self.auth_method,
        )


def _sign_in(monkeypatch: pytest.MonkeyPatch, origin: str) -> Provider:
    """Make *origin* the service of a stored sign-in the test can renew or replace."""
    provider = Provider()
    upstream = kiro_calls.KiroSignIn(provider=lambda: provider, origins={"us-east-1": origin})
    monkeypatch.setattr(kiro_calls, "KIRO_UPSTREAM", upstream)
    monkeypatch.setattr(cloud, "stored_sign_in", lambda: provider.generation)
    return provider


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
    provider = _sign_in(monkeypatch, origin)
    session = await cloud.UploadSession.from_login()
    namespace = "CREW-INSTANCES" if operation == "GetMemory" else NAMESPACE
    memory = cloud.CloudMemory(namespace, session.call)
    refused = "UnauthorizedException" if status == 401 else "ForbiddenException"
    fake.replies = [(status, _error(refused)), (200, {})]
    post = kiro_calls._post

    async def switch_during_post(url, body, signed):
        # The next login: another credential under a sign-in generation of its own.
        provider.token = RENEWED
        provider.generation = "gen-2"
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


ITEM = {"namespace": NAMESPACE, "clientToken": "r", "content": "private A"}


@pytest.mark.asyncio
async def test_a_renewed_token_of_the_pinned_sign_in_is_what_the_next_request_carries(
    bff, monkeypatch
) -> None:
    fake, origin = bff
    provider = _sign_in(monkeypatch, origin)
    session = await cloud.UploadSession.from_login()
    memory = cloud.CloudMemory(NAMESPACE, session.call)

    await memory.put(ITEM)
    provider.token = RENEWED
    await memory.put(ITEM)

    # The stale token is not sent again: the service would refuse it once it lapses.
    assert [r["headers"]["Authorization"] for r in fake.seen] == [
        f"Bearer {TOKEN}",
        f"Bearer {RENEWED}",
    ]
    assert (await cloud.UploadSession.from_login()).credential_pin == session.credential_pin


def _become(provider: Provider, changed: str) -> None:
    if changed == "sign_in":
        provider.generation = "gen-2"
    elif changed == "profile":
        provider.profile_arn = PROFILE.replace("EXAMPLE", "OTHER")
    elif changed == "provider":
        provider.provider = "Github"
    else:
        provider.auth_method = "external_idp"


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["sign_in", "profile", "provider", "token_type"])
@pytest.mark.parametrize("renewed", [False, True])
async def test_another_identity_between_two_requests_is_refused_and_sends_nothing(
    bff, monkeypatch, changed, renewed
) -> None:
    fake, origin = bff
    provider = _sign_in(monkeypatch, origin)
    provider.profile_arn, provider.auth_method = PROFILE, "IdC"
    session = await cloud.UploadSession.from_login()
    memory = cloud.CloudMemory(NAMESPACE, session.call)
    await memory.put(ITEM)

    _become(provider, changed)
    if renewed:
        provider.token = RENEWED
    with pytest.raises(cloud.CloudError) as refused:
        await memory.put(ITEM)

    assert refused.value.kind == cloud.KIND_ACCOUNT_UNVERIFIED
    assert [r["headers"]["Authorization"] for r in fake.seen] == [f"Bearer {TOKEN}"]
    assert (await cloud.UploadSession.from_login()).credential_pin != session.credential_pin


@pytest.mark.asyncio
async def test_a_profile_of_another_region_is_another_endpoint_and_is_refused(
    bff, monkeypatch
) -> None:
    fake, origin = bff
    provider = Provider()
    provider.profile_arn = PROFILE
    upstream = kiro_calls.KiroSignIn(
        provider=lambda: provider,
        origins={"us-east-1": origin, "eu-central-1": f"{origin}/eu"},
    )
    monkeypatch.setattr(kiro_calls, "KIRO_UPSTREAM", upstream)
    monkeypatch.setattr(cloud, "stored_sign_in", lambda: provider.generation)
    session = await cloud.UploadSession.from_login()

    provider.profile_arn = PROFILE.replace("us-east-1", "eu-central-1")
    with pytest.raises(cloud.CloudError) as refused:
        await cloud.CloudMemory(NAMESPACE, session.call).put(ITEM)

    assert refused.value.kind == cloud.KIND_ACCOUNT_UNVERIFIED and fake.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize("moment", ["capture", "request"])
async def test_a_sign_in_that_completes_while_a_call_is_signed_is_refused(
    bff, monkeypatch, moment
) -> None:
    fake, origin = bff
    provider = _sign_in(monkeypatch, origin)
    session = await cloud.UploadSession.from_login()
    sign = kiro_calls.KIRO_UPSTREAM.sign

    async def sign_in_lands(**kwargs):
        # The credential read here is the earlier sign-in's; the vault then moves on.
        signed = await sign(**kwargs)
        provider.generation = "gen-2"
        return signed

    monkeypatch.setattr(kiro_calls.KIRO_UPSTREAM, "sign", sign_in_lands)
    with pytest.raises(cloud.CloudError) as refused:
        if moment == "capture":
            await cloud.UploadSession.from_login()
        else:
            await cloud.CloudMemory(NAMESPACE, session.call).put(ITEM)

    assert refused.value.kind == cloud.KIND_ACCOUNT_UNVERIFIED and fake.seen == []


@pytest.mark.asyncio
async def test_a_vault_without_a_sign_in_signs_nothing(bff, monkeypatch) -> None:
    fake, origin = bff
    provider = _sign_in(monkeypatch, origin)
    session = await cloud.UploadSession.from_login()
    signed: list[object] = []

    async def never(**kwargs):
        signed.append(kwargs)
        raise AssertionError("nothing is signed without a stored sign-in")

    monkeypatch.setattr(kiro_calls.KIRO_UPSTREAM, "sign", never)
    provider.generation = ""
    with pytest.raises(cloud.CloudError) as refused:
        await cloud.CloudMemory(NAMESPACE, session.call).put(ITEM)

    assert refused.value.kind == cloud.KIND_SIGN_IN and signed == [] and fake.seen == []


@pytest.mark.asyncio
async def test_the_pin_covers_every_signed_header_but_the_credential(bff) -> None:
    _fake, origin = bff
    provider = Provider()
    provider.profile_arn, provider.auth_method = PROFILE, "IdC"
    upstream = kiro_calls.KiroSignIn(provider=lambda: provider, origins={"us-east-1": origin})

    signed = await upstream.sign()

    # A header the upstream adds is the credential or names the identity. One that
    # is neither listed here nor in the pin would be an identity change nobody compares.
    assert set(signed.headers) == {"Authorization", *cloud.IDENTITY_HEADERS}
    pin = cloud.identity_pin(signed, "gen-1")
    provider.token = RENEWED
    assert cloud.identity_pin(await upstream.sign(), "gen-1") == pin
    assert cloud.identity_pin(signed, "gen-2") != pin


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
    first, second, third = [f"crew-{digit * 40}-0" for digit in "abc"]
    entry = {"memoryId": first, "content": "Pacific", "title": "user.tz", "metadata": OURS}
    fake.replies = [
        (
            200,
            {
                "namespace": NAMESPACE,
                "to": "v9",
                "nextToken": "page-2",
                "changes": [
                    {"type": "ADD", "memoryId": first, "changedAt": 5000, "memory": entry},
                    {
                        "type": "ADD",
                        "memoryId": second,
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
                "changes": [{"type": "REMOVE", "memoryId": third, "changedAt": 6000}],
                "nextToken": None,
            },
        ),
    ]

    listing = await _memory(origin).list_changes("v3")

    assert listing.cursor == "v9"
    assert listing.written == (first, second) and listing.removed == (third,)
    assert [seen["input"].get("nextToken") for seen in fake.seen] == [None, "page-2"]
    assert all(seen["input"]["from"] == "v3" for seen in fake.seen)


@pytest.mark.asyncio
async def test_a_listing_that_never_ends_is_given_up_not_followed_forever(bff, monkeypatch) -> None:
    fake, origin = bff
    monkeypatch.setattr(cloud, "MAX_LIST_PAGES", 3)
    fake.replies = [(200, {"to": "v9", "nextToken": str(i), "changes": []}) for i in range(3)]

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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad", [None, "page", "total", "short", 17, "x" * 53, "crew-" + "a" * 40 + "-０"]
)
async def test_refuse_incomplete_or_unbounded_listing(bff, monkeypatch, bad):
    fake, origin = bff
    rid = "crew-" + "a" * 40 + "-0"
    monkeypatch.setattr(cloud, "LIST_PAGE_SIZE", 2)
    monkeypatch.setattr(cloud, "MAX_LIST_IDS", 3)
    page = [{"type": "ADD", "memoryId": rid}] * 2
    removals = [{"type": "REMOVE", "memoryId": rid if bad in ("page", "total") else bad}]
    removals *= 3 if bad == "page" else 2 if bad == "total" else 1
    fake.replies = [
        (200, {"to": "v2", "changes": page, "nextToken": "two"}),
        (200, {"to": "v2", "changes": removals}),
    ]
    with pytest.raises(cloud.CloudError) as err:
        await _memory(origin).list_changes("v1")
    assert err.value.kind == cloud.KIND_UNAVAILABLE


@pytest.mark.asyncio
async def test_oversized_change_page_reduces_limit_without_skipping(bff, monkeypatch):
    fake, origin = bff
    monkeypatch.setattr(kiro_calls, "MAX_RESPONSE_BYTES", 400)
    rid = "crew-" + "a" * 40 + "-0"
    fake.replies = [
        (200, {"to": "v2", "changes": [], "nextToken": "unread"}),
        (200, {"to": "v2", "changes": [{"content": "x" * 401}]}),
        (200, {"to": "v2", "changes": [{"memoryId": rid, "type": "REMOVE"}]}),
    ]
    listing = await _memory(origin).list_changes("v1")
    assert listing.removed == (rid,) and listing.cursor == "v2"
    before, after = [call["input"] for call in fake.seen[1:]]
    assert after == {**before, "maxResults": before["maxResults"] // 2}
    assert after["from"] == "v1" and after["nextToken"] == "unread"


@pytest.mark.asyncio
async def test_full_change_listing_keeps_its_record_budget_after_smaller_pages(bff, monkeypatch):
    fake, origin = bff
    monkeypatch.setattr(cloud, "LIST_PAGE_SIZE", 4)
    monkeypatch.setattr(cloud, "MAX_LIST_PAGES", 2)
    monkeypatch.setattr(cloud, "MAX_LIST_IDS", 8)
    monkeypatch.setattr(kiro_calls, "MAX_RESPONSE_BYTES", 400)
    ids = [f"crew-{i:040x}-0" for i in range(5)]
    rows = [{"type": "ADD", "memoryId": rid} for rid in ids]
    fake.replies = [
        (200, {"changes": [{"content": "x" * 401}]}),
        (200, {"to": "v2", "changes": rows[:2], "nextToken": "two"}),
        (200, {"to": "v2", "changes": rows[2:4], "nextToken": "four"}),
        (200, {"to": "v2", "changes": rows[4:]}),
    ]
    listing = await _memory(origin).list_changes(None)
    assert listing.written == tuple(ids) and listing.cursor == "v2"
    assert [call["input"]["maxResults"] for call in fake.seen] == [4, 2, 2, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "last", ["a", "", 7, "x" * 4097], ids=["repeat", "empty", "number", "too long"]
)
async def test_a_change_listing_refuses_a_bad_continuation(bff, last):
    fake, origin = bff
    row = {"type": "ADD", "memoryId": "crew-" + "a" * 40 + "-0"}
    fake.replies = [
        (200, {"to": "v2", "changes": [row], "nextToken": token}) for token in ("a", "b", last)
    ] + [(200, {"to": "v2", "changes": []})]
    with pytest.raises(cloud.CloudError) as failed:
        await _memory(origin).list_changes(None)
    assert failed.value.kind == cloud.KIND_UNAVAILABLE and len(fake.seen) == 3
