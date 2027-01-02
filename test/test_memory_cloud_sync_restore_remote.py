"""Restore wire contracts at the HTTP boundary, without a listener or a real sign-in."""

from __future__ import annotations

import asyncio
import json
import threading
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home
from memory_cloud_sync_helpers import refuse_sync, sync_on_home, turn_sync_setting  # noqa: F401

from kiro_crew.apps import kiro_calls
from kiro_crew.apps.rpc_cbor import cbor_decode, cbor_encode
from kiro_crew.memory_cloud_sync import cloud, records
from kiro_crew.memory_cloud_sync import restore_remote as remote


@pytest.fixture(autouse=True)
def _the_owner_turned_sync_on(sync_on_home):  # noqa: F811 -- the imported fixture
    """Account memory sync is off by default; these tests are of a home that has it on."""


pytestmark = pytest.mark.asyncio
ID = "a" * 32
OTHER_ID = "b" * 32
REGISTRY = "CREW-INSTANCES"
NAMESPACE = f"CREW-{ID}"
VERSION = "version-held-by-staging"
BFF = "https://app.kiro.dev/service/KiroWebBearerService/operation/"
FILES = "https://kirokura.kiro.dev"
PROFILE = "arn:aws:codewhisperer:us-east-1:123456789012:profile/Example"


def registration(instance_id=ID, name="This home"):
    row = records.instance_input(instance_id, name, host="host", version="1", synced_at=123)
    row["metadata"][records.META_OWNER_BINDING] = "a" * 64
    return {**row, "memoryId": row["clientToken"], "status": "active"}


def held():
    """The listing of an instance namespace that holds one record."""
    return bff({"memories": [{"memoryId": "x", "status": "active"}]})


class Response:
    def __init__(
        self, chunks, media="application/x-ndjson", *, status=200, length=None, headers=None
    ):
        self.chunks = chunks
        self.content = self
        self.headers = headers or {}
        self.content_length = length
        self.content_type = media
        self.status = status
        self.reads = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def iter_chunked(self, size):
        for chunk in self.chunks:
            assert len(chunk) <= size <= 64 * 1024
            self.reads += 1
            yield chunk


def bff(body, status=200):
    return Response(
        [cbor_encode(body)],
        "application/cbor",
        status=status,
        headers={"smithy-protocol": "rpc-v2-cbor"},
    )


def mint(token="files-only"):
    return Response([json.dumps({"session_token": token}).encode()], "application/json")


class Wire:
    def __init__(self):
        self.replies = []
        self.calls = []

    def __call__(self, **opts):
        return Http(self, opts)


class Http:
    def __init__(self, wire, options):
        self.wire = wire
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    def _take(self, method, url, args):
        assert args["allow_redirects"] is False
        assert self.options["timeout"].total > 0
        self.wire.calls.append((method, url, args))
        if url.startswith(FILES):
            assert self.options["auto_decompress"] is False
            assert self.options["headers"]["Accept-Encoding"] == "identity"
        return self.wire.replies.pop(0)

    def post(self, url, **kwargs):
        return self._take("POST", url, kwargs)

    def get(self, url, **kwargs):
        return self._take("GET", url, kwargs)


@pytest.fixture
def wire(monkeypatch):
    fake = Wire()
    signed = kiro_calls.SignedCall(
        "https://app.kiro.dev",
        {
            "Authorization": "Bearer host-only",
            "X-Kiro-Idp": "AWSIdC",
            "X-Kiro-Profile-Arn": PROFILE,
        },
        rejected="host-only",
    )
    fake.sign = AsyncMock(return_value=signed)
    monkeypatch.setattr(kiro_calls.KiroSignIn, "sign", fake.sign)
    monkeypatch.setattr(remote.aiohttp, "ClientSession", fake)
    monkeypatch.setattr(remote, "resolve_proxy", lambda _: None)
    monkeypatch.setattr(kiro_calls, "resolve_proxy", lambda _: None)
    return fake


async def test_catalog_download_verify_all_use_one_login(wire):
    signed = await remote.RestoreRemote.from_login()
    wire.sign.side_effect = AssertionError("must not resolve the login again")
    wrong_namespace = registration()
    wrong_namespace["metadata"]["crew.namespace"] = f"CREW-{OTHER_ID}"
    raw = b'{"format":"kiro-crew-memory/1"}\n'
    wire.replies = [
        bff(
            {
                "memories": [
                    wrong_namespace,
                    {**registration(), "status": "retired"},
                    registration(),
                ],
                "nextToken": "page2",
            }
        ),
        bff({"memories": [registration(OTHER_ID, "Other home")], "nextToken": None}),
        held(),
        held(),
        bff({"memory": registration()}),
        mint(),
        Response([raw[:3], raw[3:]], length=len(raw)),
        bff({"memory": registration()}),
        bff({"memories": []}),
        bff({"namespace": NAMESPACE, "from": VERSION, "to": VERSION, "changes": []}),
    ]
    assert await signed.instances() == {ID: "This home", OTHER_ID: "Other home"}
    dest = BytesIO()
    await signed.download(ID, remote.file_sink(dest))
    assert dest.getvalue() == raw
    await signed.verify_unchanged(ID, VERSION, record_revisions={})
    assert not wire.replies
    wire.sign.assert_awaited_once_with()
    assert [(method, url) for method, url, _ in wire.calls] == [
        ("POST", BFF + "ListMemories"),
        ("POST", BFF + "ListMemories"),
        ("POST", BFF + "ListMemories"),
        ("POST", BFF + "ListMemories"),
        ("POST", BFF + "GetMemory"),
        ("POST", FILES + "/v1/session"),
        ("GET", FILES + "/v1/me/crew-memory-snapshots/" + ID),
        ("POST", BFF + "GetMemory"),
        ("POST", BFF + "ListMemories"),
        ("POST", BFF + "ListMemoryChanges"),
    ]
    # Calls 2 and 3 ask whether each registered instance holds memory.
    assert sorted(cbor_decode(wire.calls[i][2]["data"])["namespace"] for i in (2, 3)) == sorted(
        [NAMESPACE, records.namespace_for_instance(OTHER_ID)]
    )
    first_page = {"namespace": REGISTRY, "maxResults": 100}
    lookup = {"namespace": REGISTRY, "memoryId": ID}
    for index, payload in [
        (0, first_page),
        (1, {**first_page, "nextToken": "page2"}),
        (4, lookup),
        (7, lookup),
        (8, {"namespace": NAMESPACE, "maxResults": 100}),
        (9, {"namespace": NAMESPACE, "from": VERSION, "to": "latest", "maxResults": 100}),
    ]:
        args = wire.calls[index][2]
        assert args["headers"]["Authorization"] == "Bearer host-only"
        assert cbor_decode(args["data"]) == payload
    assert wire.calls[5][2]["headers"] == {
        "Authorization": "Bearer host-only",
        "TokenType": "SSO_OIDC",
        "X-Kiro-Profile-Arn": PROFILE,
    }
    assert "data" not in wire.calls[5][2]
    # The Files session stays the bearer. The same login rides beside it in the session
    # refresh's own headers, so Files can ask the policy owner about this read.
    assert wire.calls[6][2]["headers"] == {
        "Authorization": "Bearer files-only",
        "Accept": "application/x-ndjson",
        "X-Kiro-Token": "host-only",
        "TokenType": "SSO_OIDC",
        "X-Kiro-Profile-Arn": PROFILE,
    }
    assert "X-Kiro-Idp" not in wire.calls[6][2]["headers"]
    assert "host-only" not in repr(signed)


@pytest.mark.parametrize(
    "profile",
    [
        None,
        "bad",
        PROFILE.replace("us-east-1", "eu-central-1"),
        PROFILE.replace("arn:aws:", "arn:aws-cn:"),
    ],
)
async def test_no_regional_or_profile_fallback(wire, profile):
    headers = wire.sign.return_value.headers
    if profile is None:
        del headers["X-Kiro-Profile-Arn"]
    else:
        headers["X-Kiro-Profile-Arn"] = profile
    with pytest.raises(cloud.CloudError, match="kiro_region_unsupported"):
        await remote.RestoreRemote.from_login()
    assert not wire.calls


async def test_external_token_type_and_no_requester_endpoint(wire):
    headers = wire.sign.return_value.headers
    headers.update({"X-Kiro-Idp": "ExternalOIDC", "TokenType": "EXTERNAL_IDP"})
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memory": registration()}), mint(), Response([b"data"])]
    await signed.download(ID, remote.file_sink(BytesIO()))
    assert wire.calls[1][2]["headers"]["TokenType"] == "EXTERNAL_IDP"
    assert wire.calls[2][2]["headers"]["TokenType"] == "EXTERNAL_IDP"
    assert wire.calls[2][2]["headers"]["X-Kiro-Token"] == "host-only"
    wire.sign.return_value = kiro_calls.SignedCall("https://wrong.invalid", headers)
    with pytest.raises(cloud.CloudError, match="kiro_region_unsupported"):
        await remote.RestoreRemote.from_login()
    del headers["TokenType"]
    wire.sign.return_value = kiro_calls.SignedCall("https://app.kiro.dev", headers)
    with pytest.raises(cloud.CloudError, match="sign_in"):
        await remote.RestoreRemote.from_login()
    assert len(wire.calls) == 3


@pytest.mark.parametrize("instance_id", [ID + "\n", ID + "?x=1", "../me", ""])
async def test_reject_bad_id_before_lookup(wire, instance_id):
    signed = await remote.RestoreRemote.from_login()
    with pytest.raises(cloud.CloudError, match="invalid"):
        await signed.download(instance_id, remote.file_sink(BytesIO()))
    assert not wire.calls


@pytest.mark.parametrize(
    "row",
    [
        registration(OTHER_ID),
        {**registration(), "status": "retired"},
        {**registration(), "namespace": NAMESPACE},
        {**registration(), "metadata": {}},
        {
            **registration(),
            "metadata": {**registration()["metadata"], "crew.namespace": "KNOWLEDGE"},
        },
    ],
)
async def test_cached_catalog_never_authorizes_a_download(wire, row):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memories": [registration()]}), held(), bff({"memory": row})]
    assert ID in await signed.instances()
    with pytest.raises(cloud.CloudError, match="forbidden"):
        await signed.download(ID, remote.file_sink(BytesIO()))
    assert [url for _, url, _ in wire.calls] == [BFF + "ListMemories"] * 2 + [BFF + "GetMemory"]


async def test_a_registration_whose_memory_is_gone_is_not_a_source(wire, monkeypatch):
    """An emptied instance stays registered in the account; it names nothing to load."""
    monkeypatch.setattr(remote, "_CATALOG_CHECKS", 1)  # one at a time: the replies are in order
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memories": [registration(), registration(OTHER_ID, "Emptied home")]}),
        held(),
        bff({"memories": []}),
    ]
    assert await signed.instances() == {ID: "This home"}
    asked = [args["data"] for _, _, args in wire.calls[1:]]
    assert sorted(cbor_decode(body)["namespace"] for body in asked) == sorted(
        [NAMESPACE, records.namespace_for_instance(OTHER_ID)]
    )


async def test_an_instance_whose_live_records_start_on_a_later_page_is_a_source(wire):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memories": [registration()]}),
        bff({"memories": [], "nextToken": "after-retired"}),
        held(),
    ]
    assert await signed.instances() == {ID: "This home"}


async def test_a_namespace_that_cannot_be_listed_gives_no_partial_catalog(wire, monkeypatch):
    monkeypatch.setattr(remote, "_CATALOG_CHECKS", 1)  # one at a time: the replies are in order
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memories": [registration(), registration(OTHER_ID, "Other home")]}),
        held(),
        bff({"__type": "InternalServerException"}, status=500),
    ]
    with pytest.raises(cloud.CloudError):
        await signed.instances()


async def test_a_failed_check_ends_the_checks_still_out(monkeypatch):
    """Once one namespace cannot be listed the list has failed: no other check goes on."""
    signed = object.__new__(remote.RestoreRemote)
    ids = [f"{n:032x}" for n in range(1, 4)]
    started: list[str] = []
    ended: list[str] = []
    all_out = asyncio.Event()
    never = asyncio.Event()

    async def pages(namespace, slots):
        if namespace == records.INSTANCES_NAMESPACE:
            yield [registration(instance_id, "Home") for instance_id in ids]
            return
        started.append(namespace)
        if len(started) == len(ids):
            all_out.set()
        if namespace == records.namespace_for_instance(ids[0]):
            await all_out.wait()  # the others are out before this one fails
            raise cloud.CloudError("ListMemories", cloud.KIND_UNAVAILABLE)
        try:
            await never.wait()
        except asyncio.CancelledError:
            ended.append(namespace)
            raise
        yield [{"memoryId": "held"}]

    monkeypatch.setattr(signed, "_memory_pages", pages, raising=False)
    with pytest.raises(cloud.CloudError) as failed:
        # The ceiling only names a hang (a check that was never cancelled); it decides nothing.
        await asyncio.wait_for(signed.catalog(), 60)
    assert failed.value.kind == cloud.KIND_UNAVAILABLE
    assert sorted(ended) == sorted(started[1:]) and len(started) == 3


@pytest.mark.parametrize("token", ["repeated", "", 1, "a" * 4097])
async def test_invalid_pagination_never_returns_partial_catalog(wire, token):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memories": [registration()], "nextToken": "repeated"}),
        bff({"memories": [], "nextToken": token}),
    ]
    with pytest.raises(cloud.CloudError, match="invalid"):
        await signed.instances()


@pytest.mark.parametrize(
    "changes",
    [
        {"to": "advanced"},
        {"to": "behind"},
        {"changes": [{"type": "REMOVE"}]},
        {"namespace": "KNOWLEDGE"},
        {"from": "wrong"},
        {"nextToken": "page"},
        {"nextToken": ""},
        {"nextToken": 7},
        {"nextToken": "x" * 4097},
        {"changes": None},
    ],
)
async def test_only_exact_final_version_can_be_applied(wire, changes):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memory": registration()}),
        bff({"memories": []}),
        bff({"namespace": NAMESPACE, "from": VERSION, "to": VERSION, "changes": [], **changes}),
    ]
    with pytest.raises(cloud.CloudError):
        await signed.verify_unchanged(ID, VERSION, record_revisions={})
    assert len(wire.calls) == 3


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (410, "MemoryVersionGoneException", "gone"),
        (401, "", "sign_in"),
        (403, "MemorySyncDisabledException", "disabled"),
        (404, "ResourceNotFoundException", "not_found"),
    ],
)
async def test_pruned_or_denied_freshness_never_retries_from_scratch(wire, status, error, kind):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memory": registration()}),
        bff({"memories": []}),
        bff({"__type": error, "message": "do-not-display"}, status),
    ]
    with pytest.raises(cloud.CloudError) as exc:
        await signed.verify_unchanged(ID, VERSION, record_revisions={})
    assert exc.value.kind == kind
    assert "do-not-display" not in str(exc.value)
    wire.sign.assert_awaited_once_with()
    assert len(wire.calls) == 3


@pytest.mark.parametrize(
    "bad_session",
    [
        Response([], status=302, headers={"Location": "https://wrong.invalid"}),
        Response([b"{}"], "application/json"),
        mint("invalid\r\nheader"),
        Response([b"{"], "application/json"),
        Response([b"x"], "application/json", length=65537),
    ],
)
async def test_rejected_exchange_never_reaches_download(wire, bad_session):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memory": registration()}), bad_session]
    with pytest.raises(cloud.CloudError):
        await signed.download(ID, remote.file_sink(BytesIO()))
    assert len(wire.calls) == 2


@pytest.mark.parametrize(
    ("reply", "written"),
    [
        (Response([], status=307, headers={"Location": "https://wrong.invalid"}), b""),
        (Response([b"bad"], status=206), b""),
        (Response([b"bad"], "text/html"), b""),
        (Response([b"bad"], headers={"Content-Encoding": "gzip"}), b""),
        (Response([b"bad"], headers={"Content-Range": "bytes 0-2/4"}), b""),
        (Response([b"bad"], length=8), b""),
        (Response([b"ab", b"cd"]), b"ab"),
        (Response([b"ab"], length=3), b"ab"),
        (Response([]), b""),
    ],
)
async def test_bad_stream_must_be_discarded_and_never_writes_over_limit(
    wire, monkeypatch, reply, written
):
    monkeypatch.setattr(remote, "MAX_SNAPSHOT_BYTES", 3)
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memory": registration()}), mint(), reply]
    dest = BytesIO()
    with pytest.raises(cloud.CloudError):
        await signed.download(ID, remote.file_sink(dest))
    assert dest.getvalue() == written
    assert len(wire.calls) == 3


async def test_the_next_chunk_is_read_only_once_the_last_one_is_kept(wire):
    """One chunk in flight: a slow disk slows the download, it does not fill memory."""
    signed = await remote.RestoreRemote.from_login()
    reply = Response([b"ab", b"cd", b"ef"])
    wire.replies = [bff({"memory": registration()}), mint(), reply]
    order: list[tuple[str, int]] = []

    async def slow(chunk: bytes) -> None:
        order.append(("handed " + chunk.decode(), reply.reads))
        for _ in range(3):  # a reader that did not wait would read on in these turns
            await asyncio.sleep(0)
        order.append(("kept " + chunk.decode(), reply.reads))

    await signed.download(ID, slow)
    assert order == [
        ("handed ab", 1),
        ("kept ab", 1),
        ("handed cd", 2),
        ("kept cd", 2),
        ("handed ef", 3),
        ("kept ef", 3),
    ]


async def test_the_chunk_that_crosses_the_limit_never_reaches_the_sink(wire, monkeypatch):
    monkeypatch.setattr(remote, "MAX_SNAPSHOT_BYTES", 5)
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memory": registration()}), mint(), Response([b"abc", b"def", b"ghi"])]
    kept = bytearray()

    async def keep(chunk: bytes) -> None:
        kept.extend(chunk)

    with pytest.raises(cloud.CloudError) as exc:
        await signed.download(ID, keep)
    assert (exc.value.operation, exc.value.kind) == ("FilesDownload", cloud.KIND_INVALID)
    assert bytes(kept) == b"abc"


async def test_a_file_sink_writes_in_a_worker_and_a_chunk_it_cannot_keep_ends_the_download(wire):
    loop_thread = threading.get_ident()

    class Disk(BytesIO):
        def __init__(self, full_after: int) -> None:
            super().__init__()
            self.threads: list[int] = []
            self.full_after = full_after

        def write(self, chunk) -> int:
            self.threads.append(threading.get_ident())
            if len(self.threads) > self.full_after:
                raise OSError(28, "synthetic: no space left")
            return super().write(chunk)

    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memory": registration()}), mint(), Response([b"ab", b"cd"])]
    disk = Disk(full_after=2)
    await signed.download(ID, remote.file_sink(disk))
    assert disk.getvalue() == b"abcd"
    assert len(disk.threads) == 2 and loop_thread not in disk.threads

    reply = Response([b"ab", b"cd", b"ef"])
    wire.replies = [bff({"memory": registration()}), mint(), reply]
    full = Disk(full_after=1)
    with pytest.raises(cloud.CloudError) as exc:
        await signed.download(ID, remote.file_sink(full))
    assert (exc.value.operation, exc.value.kind) == ("FilesDownload", cloud.KIND_UNAVAILABLE)
    # The failed chunk ends the read: nothing after it is fetched or written.
    assert full.getvalue() == b"ab" and reply.reads == 2 and loop_thread not in full.threads


@pytest.mark.parametrize("active", [set(), {"x"}, {"x", "y", "z"}, {"x", "y"}])
async def test_check_live_ids_before_async_version_is_published(wire, active):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memory": registration()}),
        bff({"memories": [], "nextToken": "after-retired"}),
        bff({"memories": [{"memoryId": key, "status": "active"} for key in sorted(active)]}),
    ]
    staged_ids = {"x", "y"}
    if active != staged_ids:
        with pytest.raises(cloud.CloudError, match="conflict"):
            await signed.verify_unchanged(
                ID, VERSION, record_revisions=dict.fromkeys(staged_ids, 0)
            )
        assert len(wire.calls) == 3
    else:
        wire.replies.append(
            bff(
                {
                    "namespace": NAMESPACE,
                    "from": VERSION,
                    "to": VERSION,
                    "changes": [],
                    "nextToken": None,
                }
            )
        )
        await signed.verify_unchanged(ID, VERSION, record_revisions=dict.fromkeys(staged_ids, 0))
        assert wire.calls[-1][1] == BFF + "ListMemoryChanges"
    assert cbor_decode(wire.calls[1][2]["data"]) == {"namespace": NAMESPACE, "maxResults": 100}
    assert staged_ids == {"x", "y"}


class Account:
    """The BFF as the live comparison calls it, holding *count* live records."""

    def __init__(self, monkeypatch, count: int, *, fits: int = 100) -> None:
        self.ids = [f"record-{index}" for index in range(count)]
        self.fits = fits
        self.asked: list[tuple[int, str]] = []
        monkeypatch.setattr(kiro_calls, "call_kiro_as_crew", self)

    async def __call__(self, operation, payload, *, signed=None, upstream=None):
        if operation == "GetMemory":
            return {"memory": registration()}
        if operation == "ListMemoryChanges":
            return {"namespace": NAMESPACE, "from": VERSION, "to": VERSION, "changes": []}
        assert operation == "ListMemories" and payload["namespace"] == NAMESPACE
        size, start = payload["maxResults"], int(payload.get("nextToken", "0"))
        self.asked.append((size, payload.get("nextToken", "")))
        if size > self.fits:
            raise kiro_calls.ReplyTooLarge(502, "kiro_bad_reply", "The Kiro reply is too large.")
        page = self.ids[start : start + size]
        more = {"nextToken": str(start + size)} if start + size < len(self.ids) else {}
        return {"memories": [{"memoryId": key, "status": "active"} for key in page], **more}


async def test_a_page_too_large_to_read_is_asked_for_again_with_fewer_records(wire, monkeypatch):
    signed = await remote.RestoreRemote.from_login()
    account = Account(monkeypatch, 60, fits=30)

    await signed.verify_unchanged(ID, VERSION, record_revisions=dict.fromkeys(account.ids, 0))

    assert account.asked == [(100, ""), (50, ""), (25, ""), (25, "25"), (25, "50")]


async def test_a_snapshot_of_more_rows_than_one_erase_listing_is_still_compared(wire, monkeypatch):
    """Upload has no row cap of its own; the comparison follows every row a snapshot may hold."""
    signed = await remote.RestoreRemote.from_login()
    account = Account(monkeypatch, cloud.MAX_LIST_PAGES * cloud.MEMORIES_PAGE_SIZE + 1)

    await signed.verify_unchanged(ID, VERSION, record_revisions=dict.fromkeys(account.ids, 0))

    assert len(account.asked) == cloud.MAX_LIST_PAGES + 1


async def test_a_live_listing_longer_than_a_snapshot_may_be_is_given_up(wire, monkeypatch):
    monkeypatch.setattr(remote, "MAX_ROWS", 300)
    signed = await remote.RestoreRemote.from_login()
    account = Account(monkeypatch, 500)

    with pytest.raises(cloud.CloudError, match="unavailable"):
        await signed.verify_unchanged(ID, VERSION, record_revisions=dict.fromkeys(account.ids, 0))
    assert len(account.asked) == 4


async def test_unbound_or_deleted_registration_never_mints_a_session(wire):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"__type": "ResourceNotFoundException"}, 404)]
    with pytest.raises(cloud.CloudError, match="not_found"):
        await signed.download(ID, remote.file_sink(BytesIO()))
    assert len(wire.calls) == 1


async def test_different_revision_before_view_update_refuses_install(wire):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memory": registration()}),
        bff({"memories": [{"memoryId": "x", "status": "active", "revision": 2}]}),
    ]
    with pytest.raises(cloud.CloudError, match="conflict"):
        await signed.verify_unchanged(ID, VERSION, record_revisions={"x": 1})
    assert len(wire.calls) == 2


async def test_registry_without_server_owner_binding_refuses_exchange(wire):
    signed = await remote.RestoreRemote.from_login()
    row = registration()
    del row["metadata"][records.META_OWNER_BINDING]
    wire.replies = [bff({"memory": row})]
    with pytest.raises(cloud.CloudError, match="account_unverified"):
        await signed.download(ID, remote.file_sink(BytesIO()))
    assert len(wire.calls) == 1


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (403, "forbidden"),
        (400, "unavailable"),
        (401, "sign_in"),
        (404, "not_found"),
        (429, "throttled"),
        (503, "unavailable"),
    ],
)
async def test_files_policy_refusal_stages_nothing_and_is_not_replayed(wire, status, kind):
    """Files asks the policy owner per read: its no wins over the registration check here."""
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [
        bff({"memory": registration()}),
        mint(),
        Response([b'{"code":"do-not-display"}'], "application/json", status=status),
    ]
    dest = BytesIO()
    with pytest.raises(cloud.CloudError) as exc:
        await signed.download(ID, remote.file_sink(dest))
    assert (exc.value.operation, exc.value.kind) == ("FilesDownload", kind)
    assert "do-not-display" not in str(exc.value) and "host-only" not in str(exc.value)
    assert dest.getvalue() == b""
    # One exchange and one read: no second session, no retry, no other origin.
    assert [url for _, url, _ in wire.calls] == [
        BFF + "GetMemory",
        FILES + "/v1/session",
        FILES + "/v1/me/crew-memory-snapshots/" + ID,
    ]
    wire.sign.assert_awaited_once_with()


@pytest.mark.parametrize("authorization", ["Basic host-only", "Bearer ", "Bearer a b", "host-only"])
async def test_a_login_that_is_not_one_bearer_token_sends_nothing_to_files(wire, authorization):
    signed = await remote.RestoreRemote.from_login()
    signed._signed.headers["Authorization"] = authorization
    wire.replies = [bff({"memory": registration()})]
    with pytest.raises(cloud.CloudError, match="sign_in"):
        await signed.download(ID, remote.file_sink(BytesIO()))
    assert [url for _, url, _ in wire.calls] == [BFF + "GetMemory"]


# -- this Crew's own controls are asked when each request is sent --


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home whose setting a test can turn off while a restore is under way."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path)
    turn_sync_setting(tmp_path, True)
    forget_declared_stores(monkeypatch)
    return tmp_path


@pytest.mark.parametrize("how", ["setting", "policy"])
async def test_sync_turned_off_after_the_list_sends_no_request_of_the_download(
    wire, home, monkeypatch, how
):
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memories": [registration()]}), held()]
    assert await signed.instances() == {ID: "This home"}

    # The owner turns sync off (or a policy forbids it) while the list is on screen.
    code = refuse_sync(monkeypatch, home, how)
    kept = BytesIO()

    with pytest.raises(cloud.SyncRefused) as stopped:
        await signed.download(ID, remote.file_sink(kept))

    assert stopped.value.kind == code
    assert len(wire.calls) == 2, "only the list was sent: no owner check, no session, no snapshot"
    assert kept.getvalue() == b""
    with pytest.raises(cloud.SyncRefused):
        await signed.verify_unchanged(ID, VERSION, record_revisions={})
    with pytest.raises(cloud.SyncRefused):
        await signed.instances()
    assert len(wire.calls) == 2


@pytest.mark.parametrize("refused_before", ["FilesSession", "FilesDownload"])
async def test_sync_turned_off_during_a_download_sends_no_later_request(
    wire, home, monkeypatch, refused_before
):
    """Off once the owner check has passed: no Files session. Off once the session
    is minted: the snapshot is not asked for."""
    signed = await remote.RestoreRemote.from_login()
    wire.replies = [bff({"memory": registration()}), mint()]
    asked: list[str] = []
    allowed = cloud.still_allowed

    async def still_allowed(operation, *, audit_tool=""):
        asked.append(operation)
        if operation == refused_before:
            refuse_sync(monkeypatch, home, "setting")
        await allowed(operation, audit_tool=audit_tool)

    monkeypatch.setattr(cloud, "still_allowed", still_allowed)
    kept = BytesIO()

    with pytest.raises(cloud.SyncRefused) as stopped:
        await signed.download(ID, remote.file_sink(kept))

    assert stopped.value.kind == "sync_off" and kept.getvalue() == b""
    sent = [url.startswith(FILES) for _method, url, _args in wire.calls]
    assert sent == ([False] if refused_before == "FilesSession" else [False, True])
    assert asked[-1] == refused_before
