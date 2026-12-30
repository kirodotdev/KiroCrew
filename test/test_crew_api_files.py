"""``POST /v1/files`` and ``DELETE /v1/files/{file_id}``, and the store behind them.

Token auth is driven with the app credential a real local authorization issued, to
show which credentials reach the handler. The handlers then run on a real aiohttp
server whose middleware publishes what token auth publishes (the owner's session, or
a verified app credential), so every request carries a real multipart body.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import aiohttp
import pytest
import pytest_asyncio
import test_crew_api_app_credential as kit
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import member_records
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_file_records as records
from kiro_crew.dashboard import crew_api_files as files
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.routes import crew_api

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 28
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PATHS = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def world(tmp_path: Path, monkeypatch):
    """The file store, its clock and the handlers' audit, on this test's directories."""
    seen = SimpleNamespace(
        audit=Mock(spec=["log_api_access"]),
        clock=_Clock(),
        idem=idempotency.IdempotencyStore(directory=tmp_path / "idem"),
    )
    seen.files = records.FileStore(directory=tmp_path / "files", clock=seen.clock)
    monkeypatch.setattr(files, "sel", lambda: seen.audit)
    return seen


@pytest_asyncio.fixture
async def client(world) -> AsyncIterator[TestClient]:
    """A server with the two routes. ``X-Test-Credential`` names the app credential
    (a token local authorization issued) the middleware publishes; without it the
    caller is the machine owner."""
    verify: dict[str, Any] = {}

    @web.middleware
    async def publish(request: web.Request, handler: Any) -> web.StreamResponse:
        token = request.headers.get("X-Test-Credential")
        if token:
            credential = verify["store"].verify(token)
            assert credential is not None
            request["user"] = f"app:{credential.grant_id}"
            request["app"] = f"local-grant:{credential.grant_id}"
            request["is_dashboard_user"] = False
            request[CREDENTIAL_KEY] = credential
        else:
            request["user"] = OWNER
            request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[publish])
    app["state"] = SimpleNamespace(owner_id=OWNER)
    app[records.STORE_KEY] = world.files
    app[idempotency.STORE_KEY] = world.idem
    app.router.add_post(files.PATH, files.api_file_upload)
    app.router.add_delete(files.ITEM_PATH, files.api_file_delete)
    served = TestClient(TestServer(app))
    await served.start_server()
    served.verify = verify  # type: ignore[attr-defined]
    try:
        yield served
    finally:
        await served.close()


def _app(client: TestClient, store: la.LocalAuthorization, clock, client_id: str = kit.CLIENT):
    """An app credential with ``responses:write``, as headers, and its grant id."""
    client.verify["store"] = store  # type: ignore[attr-defined]
    tokens = kit._grant(store, clock, client_id)
    return {"X-Test-Credential": tokens["access_token"]}, tokens["grant_id"]


def _form(
    data: bytes = PNG,
    filename: str | None = "shot.png",
    content_type: str = "image/png",
    purpose: str | None = "user_data",
) -> aiohttp.FormData:
    form = aiohttp.FormData()
    if purpose is not None:
        form.add_field("purpose", purpose)
    form.add_field("file", data, filename=filename, content_type=content_type)
    return form


async def _upload(client: TestClient, form: Any, headers: dict[str, str] | None = None):
    response = await client.post(files.PATH, data=form, headers=headers or {})
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, await response.json()


async def _delete(client: TestClient, file_id: str, headers: dict[str, str] | None = None):
    response = await client.delete(f"{files.PATH}/{file_id}", headers=headers or {})
    return response.status, await response.json()


def _valid(body: Any, schema: str) -> None:
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": _COMPONENTS}
    ).validate(body)


def _stored(world) -> list[str]:
    directory = world.files.directory
    return sorted(os.listdir(directory)) if directory.exists() else []


# ── wiring and token auth ────────────────────────────────────────────────────


def test_the_routes_serve_an_app_under_their_own_rows() -> None:
    for key, operation in (
        (files.UPLOAD_KEY, files.UPLOAD_OPERATION),
        (files.DELETE_KEY, files.DELETE_OPERATION),
    ):
        assert key in crew_api_auth.APP_SERVED_ROUTES
        assert ROUTES[key].scopes == frozenset({"responses:write"})
        assert ROUTES[key].entitlements == ()
        assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[key[1]] == operation
        access = route_access.ROUTES[key]
        assert (access.action, access.tier) == (operation, route_access.PREVIEW)
    assert records.FILES_KIND in member_records.RECORD_KINDS
    app = web.Application()
    crew_api.register(app)
    served = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert {files.UPLOAD_KEY, files.DELETE_KEY} <= served
    # No route reads a file's bytes back.
    assert not {k for k in served if k[1].startswith(files.PATH)} - {
        files.UPLOAD_KEY,
        files.DELETE_KEY,
    }
    assert isinstance(app[records.STORE_KEY], records.FileStore)


@pytest.mark.asyncio
async def test_token_auth_admits_an_app_with_responses_write(store, clock, audit) -> None:
    tokens = kit._grant(store, clock)
    resp, request, ran = await kit._send(
        path=files.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)
    assert kit._published(request)[CREDENTIAL_KEY].grant_id == tokens["grant_id"]


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_without_responses_write(store, clock, audit) -> None:
    tokens = kit._grant(store, clock, scope="conversations:read")
    for method, path in (("POST", files.PATH), ("DELETE", files.PATH + "/file_" + "0" * 24)):
        resp, _request, ran = await kit._send(
            path=path, method=method, headers=kit._bearer(tokens["access_token"])
        )
        assert (resp.status, kit._error(resp)["code"], ran) == (403, "insufficient_scope", False)


# ── uploads ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_uploads_an_image_and_gets_a_file(client, world) -> None:
    status, body = await _upload(client, _form())
    assert status == 201
    _valid(body, "File")
    assert body["mime_type"] == "image/png" and body["bytes"] == len(PNG)
    assert body["filename"] == "shot.png" and body["purpose"] == "user_data"
    assert body["created_at"] == int(world.clock.now)
    assert body["expires_at"] == body["created_at"] + 30 * 24 * 60 * 60
    record = world.files.load(body["id"], None)
    assert record is not None and record["created_by_grant"] is None
    assert (world.files.directory / f"{body['id']}.bin").read_bytes() == PNG
    row = world.audit.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"]) == (files.UPLOAD_OPERATION, "allowed")
    assert body["id"] in row["resources"] and "image/png" in row["resources"]
    assert "shot" not in json.dumps(world.audit.log_api_access.call_args_list, default=str)


@pytest.mark.asyncio
async def test_an_app_uploads_text_its_grant_owns(client, world, store, clock, audit) -> None:
    headers, grant = _app(client, store, clock)
    for name, mime in (
        ("a.txt", "text/plain"),
        ("b.MD", "text/markdown"),
        ("c.csv", "text/csv"),
        ("d.json", "application/json"),
    ):
        status, body = await _upload(
            client, _form("héllo".encode(), name, "application/octet-stream"), headers
        )
        assert (status, body["mime_type"]) == (201, mime)
        assert world.files.load(body["id"], grant) is not None
        assert world.files.load(body["id"], None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("form", "param"),
    [
        (_form(purpose=None), "purpose"),
        (_form(purpose="assistants"), "purpose"),
        (_form(data=b""), "file"),
    ],
)
async def test_a_body_the_contract_refuses_is_400(client, world, form, param) -> None:
    status, body = await _upload(client, form)
    assert (status, body["error"]["code"], body["error"]["param"]) == (
        400,
        "invalid_request",
        param,
    )
    assert _stored(world) == []


@pytest.mark.asyncio
async def test_a_missing_second_or_unknown_part_is_400(client, world) -> None:
    only_purpose = aiohttp.FormData(default_to_multipart=True)
    only_purpose.add_field("purpose", "user_data")
    two = _form()
    two.add_field("file", PNG, filename="again.png", content_type="image/png")
    other = _form()
    other.add_field("model", "x")
    for form, param in ((only_purpose, "file"), (two, "file"), (other, "model")):
        status, body = await _upload(client, form)
        assert (status, body["error"]["param"]) == (400, param)
    response = await client.post(files.PATH, json={"file": "x", "purpose": "user_data"})
    assert (response.status, (await response.json())["error"]["code"]) == (400, "invalid_request")
    assert _stored(world) == []


@pytest.mark.asyncio
async def test_an_apps_file_past_its_types_limit_is_413_and_stores_nothing(
    client, world, store, clock, audit
) -> None:
    headers, _grant = _app(client, store, clock)
    image = PNG + b"\x00" * files.IMAGE_MAX_BYTES
    status, body = await _upload(client, _form(image), headers)
    assert (status, body["error"]["code"]) == (413, "payload_too_large")
    text = b"a" * (files.TEXT_MAX_BYTES + 1)
    status, body = await _upload(client, _form(text, "notes.txt", "text/plain"), headers)
    assert (status, body["error"]["code"]) == (413, "payload_too_large")
    # At the limit it is kept.
    at_limit = _form(b"a" * files.TEXT_MAX_BYTES, "notes.txt", "text/plain")
    status, _ = await _upload(client, at_limit, headers)
    assert status == 201
    assert len(_stored(world)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "name"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "logo.svg"),
        (b"%PDF-1.7\n", "paper.pdf"),
        (b"\xff\xfe not utf-8", "notes.txt"),
        (b"BM" + b"\x00" * 30, "picture.bmp"),
        (b"hello", "no-extension"),
    ],
)
async def test_an_apps_type_no_turn_can_use_is_422(
    client, world, store, clock, audit, data, name
) -> None:
    headers, _grant = _app(client, store, clock)
    status, body = await _upload(client, _form(data, name, "image/png"), headers)
    assert (status, body["error"]["code"]) == (422, "capability_unavailable")
    assert _stored(world) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "name", "mime"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "logo.svg", "image/svg+xml"),
        (b"%PDF-1.7\n", "paper.pdf", "application/pdf"),
        (b"BM" + b"\x00" * 30, "picture.bmp", "image/bmp"),
        (b"hello", "no-extension", "application/octet-stream"),
        # Not called text, so no input_file part takes it.
        (b"\xff\xfe not utf-8", "notes.txt", "application/octet-stream"),
        (b"a" * (files.TEXT_MAX_BYTES + 1), "notes.txt", "text/plain"),
        (PNG, "shot.webp", "image/png"),
        (b"BMI,age\n21,40\n", "health.csv", "text/csv"),
    ],
    ids=["svg", "pdf", "bmp", "no-type", "not-utf-8", "long-text", "png-as-webp", "bm-text"],
)
async def test_the_owner_uploads_what_the_dashboards_attach_button_takes(
    client, world, data, name, mime
) -> None:
    status, body = await _upload(client, _form(data, name, "image/png"))
    assert (status, body.get("mime_type")) == (201, mime), body
    assert (world.files.directory / f"{body['id']}.bin").read_bytes() == data


@pytest.mark.asyncio
async def test_a_file_is_hashed_off_the_loop(client, monkeypatch) -> None:
    loop, hashed = threading.get_ident(), []

    def _sha256(data: bytes) -> Any:
        hashed.append(threading.get_ident())
        return hashlib.sha256(data)

    monkeypatch.setattr(files, "hashlib", SimpleNamespace(sha256=_sha256))
    assert (await _upload(client, _form()))[0] == 201
    assert hashed and loop not in hashed


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["page.png", "page.pdf", "page.docx", "page.mp4", ".png", ".pdf"])
async def test_the_owners_file_whose_bytes_are_of_another_type_is_422(client, world, name) -> None:
    status, body = await _upload(client, _form(b"<html>" + b" " * 40, name))
    assert (status, body["error"]["code"]) == (422, "capability_unavailable")
    assert _stored(world) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sized", [True, False])
async def test_the_owners_file_follows_the_dashboards_size_setting(
    client, world, monkeypatch, sized
) -> None:
    monkeypatch.setattr(files, "upload_max_bytes", lambda: 1000)
    # Past the room around the file, so its length alone refuses it; else while it is read.
    data = b"a" * (1001 if not sized else 1001 + files._MULTIPART_ROOM)
    status, body = await _upload(client, _form(data, "a.bin"))
    assert (status, body["error"]["code"]) == (413, "payload_too_large")
    assert _stored(world) == []
    assert (await _upload(client, _form(b"a" * 1000, "a.bin")))[0] == 201


@pytest.mark.asyncio
async def test_the_stored_type_follows_the_bytes_not_the_name(client) -> None:
    status, body = await _upload(client, _form(JPEG, "shot.png", "image/png"))
    assert (status, body["mime_type"], body["filename"]) == (201, "image/jpeg", "shot.png")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\me\\notes.txt", "notes.txt"),
        ("..", "file"),
        ("x" * 300 + ".txt", ("x" * 300 + ".txt")[-255:]),
    ],
)
async def test_the_filename_is_metadata_and_never_a_path(client, world, sent, kept) -> None:
    # Written by hand: aiohttp's own form percent-encodes the name, a stock client does not.
    boundary = "b" * 24
    # A quoted string escapes its backslashes, as httpx and browsers send them.
    quoted = sent.replace("\\", "\\\\")
    raw = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nuser_data\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{quoted}"\r\n'
        f"Content-Type: text/plain\r\n\r\nhello\r\n--{boundary}--\r\n"
    ).encode()
    response = await client.post(
        files.PATH, data=raw, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    status, body = response.status, await response.json()
    assert (status, body["filename"]) == (201, kept)
    assert _stored(world) == sorted([body["id"] + ".bin", body["id"] + ".json"])


def test_control_characters_never_reach_the_kept_name() -> None:
    # aiohttp's own client refuses to send these, so the rule is checked directly.
    assert files._kept_name("bad\x00name\x1f\x7f\x85.txt") == "badname.txt"
    # A bidi override would make a name read as another one.
    assert files._kept_name("invoice\u202egpj.txt") == "invoicegpj.txt"
    assert files._kept_name(None) == "file"


@pytest.mark.asyncio
async def test_a_grant_past_its_quota_is_403_and_stores_nothing(
    client, world, store, clock, audit, monkeypatch
) -> None:
    # Each file counts at least MIN_CHARGE_BYTES, so a tiny file holds a place too.
    monkeypatch.setattr(records, "GRANT_QUOTA_BYTES", records.MIN_CHARGE_BYTES * 2)
    headers, _grant = _app(client, store, clock)
    for _ in range(2):
        assert (await _upload(client, _form(), headers))[0] == 201
    before = _stored(world)
    status, body = await _upload(client, _form(), headers)
    assert (status, body["error"]["code"]) == (403, "file_storage_full")
    assert _stored(world) == before
    # The owner is not limited, and a delete makes room for the app.
    assert (await _upload(client, _form()))[0] == 201
    owned = [n.removesuffix(".json") for n in before if n.endswith(".json")]
    assert (await _delete(client, owned[0], headers))[0] == 200
    assert (await _upload(client, _form(), headers))[0] == 201


@pytest.mark.asyncio
async def test_a_body_cut_before_its_closing_boundary_is_400(client, world) -> None:
    boundary = "b" * 24
    raw = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nuser_data\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n'
        "Content-Type: text/plain\r\n\r\nhello"
    ).encode()
    response = await client.post(
        files.PATH, data=raw, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    body = await response.json()
    assert (response.status, body["error"]["code"]) == (400, "invalid_request")
    assert response.headers["Crew-API-Version"] == "1.0"
    assert _stored(world) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["no colon here", "X-Long: " + "a" * 9000])
async def test_a_part_with_a_bad_header_is_400(client, world, header) -> None:
    boundary = "b" * 24
    raw = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nuser_data\r\n'
        f"--{boundary}\r\n{header}\r\n\r\nhello\r\n--{boundary}--\r\n"
    ).encode()
    response = await client.post(
        files.PATH, data=raw, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    body = await response.json()
    assert (response.status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(world) == []


@pytest.mark.asyncio
async def test_a_charset_part_aiohttp_refuses_is_400(client, world) -> None:
    # aiohttp reads a first part named _charset_ as the body's charset and raises
    # RuntimeError for one of 32 bytes or more.
    boundary = "b" * 24
    raw = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="_charset_"\r\n\r\n'
        f"{'x' * 40}\r\n--{boundary}--\r\n"
    ).encode()
    response = await client.post(
        files.PATH, data=raw, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    body = await response.json()
    assert (response.status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(world) == []


def test_the_quota_bounds_how_many_files_a_grant_keeps(world, monkeypatch) -> None:
    assert records.charge(1) == records.MIN_CHARGE_BYTES
    assert records.charge(records.MIN_CHARGE_BYTES + 1) == records.MIN_CHARGE_BYTES + 1
    assert records.GRANT_QUOTA_BYTES // records.MIN_CHARGE_BYTES == 8192
    monkeypatch.setattr(records, "GRANT_QUOTA_BYTES", records.MIN_CHARGE_BYTES * 3)
    for _ in range(3):
        _save(world.files, "g1", b"a")
    with pytest.raises(records.StorageFull):
        _save(world.files, "g1", b"a")
    assert world.files.usage("g1") == records.MIN_CHARGE_BYTES * 3


@pytest.mark.asyncio
async def test_no_sweep_runs_at_start(world, monkeypatch) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    swept: list[int] = []
    monkeypatch.setattr(world.files, "sweep", lambda live: swept.append(len(waits)) or 0)
    app = web.Application()
    app[records.STORE_KEY] = world.files
    with pytest.raises(asyncio.CancelledError):
        await files._sweep_forever(app, sleep)
    # The first pass waits; the next comes an hour later.
    assert waits == [files.FIRST_SWEEP_AFTER_SECS, files.SWEEP_EVERY_SECS]
    assert swept == [1]


@pytest.mark.asyncio
async def test_the_default_quota_is_the_dashboard_upload_ceiling() -> None:
    from kiro_crew.acp.prompt_blocks import MAX_IMAGE_BYTES

    assert records.GRANT_QUOTA_BYTES == 512 * 1024 * 1024
    # The largest picture the gateway sends to an agent.
    assert files.IMAGE_MAX_BYTES == MAX_IMAGE_BYTES == 10 * 1024 * 1024
    assert files.TEXT_MAX_BYTES == 100 * 1024


@pytest.mark.asyncio
async def test_a_retry_with_the_same_key_gives_one_file(client, world) -> None:
    key = {"Idempotency-Key": "upload-1"}
    first = await _upload(client, _form(), key)
    again = await _upload(client, _form(), key)
    assert first[0] == again[0] == 201 and first[1]["id"] == again[1]["id"]
    assert len(_stored(world)) == 2
    status, body = await _upload(client, _form(JPEG), key)
    assert (status, body["error"]["code"]) == (422, "idempotency_key_reused")


# ── ownership and delete ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_only_the_uploader_deletes_a_file(client, world, store, clock, audit) -> None:
    app_a, grant_a = _app(client, store, clock)
    app_b, _grant_b = _app(client, store, clock, client_id="other-app")
    _, owners = await _upload(client, _form())
    _, a_file = await _upload(client, _form(), app_a)
    for file_id, headers in (
        (owners["id"], app_a),  # an app and the owner's file
        (a_file["id"], app_b),  # another grant's file
        (a_file["id"], {}),  # the owner and an app's file
        ("file_" + "f" * 24, {}),
        ("file_..", {}),
    ):
        status, body = await _delete(client, file_id, headers)
        assert (status, body["error"]["code"]) == (404, "not_found")
    assert world.files.load(a_file["id"], grant_a) is not None
    status, body = await _delete(client, a_file["id"], app_a)
    assert status == 200 and body == {"id": a_file["id"], "object": "file.deleted", "deleted": True}
    _valid(body, "Deleted")
    assert (await _delete(client, a_file["id"], app_a))[0] == 404
    row = world.audit.log_api_access.call_args.kwargs
    assert row["operation"] == files.DELETE_OPERATION and row["error"] == "not_found"


@pytest.mark.asyncio
async def test_a_file_survives_a_restart(client, world) -> None:
    _, body = await _upload(client, _form())
    again = records.FileStore(directory=world.files.directory, clock=world.clock)
    assert again.load(body["id"], None)["sha256"] == hashlib.sha256(PNG).hexdigest()


# ── retention and the sweep ──────────────────────────────────────────────────


def _save(store_: records.FileStore, grant: str | None, data: bytes = PNG) -> dict:
    return store_.save(
        data,
        filename="f.png",
        mime_type="image/png",
        purpose="user_data",
        sha256="0" * 64,
        grant=grant,
    )


def test_save_syncs_the_directory_and_its_parent_on_every_save(world, monkeypatch) -> None:
    calls: list[Path] = []

    def sync(directory: Path) -> None:
        assert len(_stored(world)) == 2 * (len(calls) // 2 + 1)
        calls.append(directory)

    monkeypatch.setattr(records, "fsync_dir", sync)
    directory = world.files.directory
    for index in range(2):
        _save(world.files, None)
        assert calls == [directory, directory.parent] * (index + 1)


def test_delete_syncs_the_directory_after_both_files_are_gone(world, monkeypatch) -> None:
    record = _save(world.files, None)
    calls: list[Path] = []

    def sync(directory: Path) -> None:
        assert _stored(world) == []
        calls.append(directory)

    monkeypatch.setattr(records, "fsync_dir", sync)
    assert world.files.delete(record["id"], None) is True
    assert calls == [world.files.directory]


@pytest.mark.asyncio
@pytest.mark.parametrize("sync_parent", [False, True])
async def test_a_failed_save_sync_keeps_the_files_and_answers_503(
    client, world, monkeypatch, sync_parent
) -> None:
    directory = world.files.directory

    def sync(path: Path) -> None:
        if path == (directory.parent if sync_parent else directory):
            raise OSError("sync failed")

    monkeypatch.setattr(records, "fsync_dir", sync)
    status, body = await _upload(client, _form())
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    names = _stored(world)
    assert len(names) == 2
    file_id = next(name.removesuffix(".json") for name in names if name.endswith(".json"))
    assert world.files.load(file_id, None) is not None
    assert (directory / f"{file_id}.bin").read_bytes() == PNG


@pytest.mark.asyncio
async def test_a_failed_delete_sync_answers_503_with_the_files_gone(
    client, world, monkeypatch
) -> None:
    record = _save(world.files, None)

    def sync(directory: Path) -> None:
        assert directory == world.files.directory
        assert _stored(world) == []
        raise OSError("sync failed")

    monkeypatch.setattr(records, "fsync_dir", sync)
    status, body = await _delete(client, record["id"])
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert world.files.load(record["id"], None) is None
    assert _stored(world) == []


def test_an_expired_file_reads_absent_and_is_swept(world) -> None:
    kept = _save(world.files, None)
    old = _save(world.files, "g1")
    world.clock.now += 10
    young = _save(world.files, "g1")
    world.clock.now = old["created_at"] + records.RETENTION_SECS
    assert world.files.load(kept["id"], None) is None
    assert world.files.sweep(lambda: {"g1"}) == 1
    assert world.files.load(young["id"], "g1") is not None
    assert world.files.delete(old["id"], "g1") is False


def test_the_sweep_removes_a_grant_that_no_longer_works(world) -> None:
    owners = _save(world.files, None)
    live = _save(world.files, "live")
    gone = _save(world.files, "revoked")
    assert world.files.sweep(lambda: frozenset({"live"})) == 1
    assert world.files.load(gone["id"], "revoked") is None
    assert world.files.load(live["id"], "live") is not None
    assert world.files.load(owners["id"], None) is not None


def test_grants_that_cannot_be_read_remove_nothing_but_expired_files(world) -> None:
    kept = _save(world.files, "maybe")
    assert world.files.sweep(lambda: None) == 0
    assert world.files.load(kept["id"], "maybe") is not None


def test_bytes_left_without_a_record_are_swept(world) -> None:
    kept = _save(world.files, None)
    orphan = records.new_file_id()
    (world.files.directory / f"{orphan}.bin").write_bytes(b"x")
    (world.files.directory / "notes.txt").write_bytes(b"not ours")
    world.files.sweep(lambda: set())
    assert sorted(os.listdir(world.files.directory)) == sorted(
        [f"{kept['id']}.bin", f"{kept['id']}.json", "notes.txt"]
    )


def test_the_sweep_reads_no_grants_when_there_are_no_files(world) -> None:
    called: list[int] = []
    assert world.files.sweep(lambda: called.append(1)) == 0
    assert called == []


def test_a_revoked_local_grant_is_not_live(store, clock) -> None:
    tokens = kit._grant(store, clock)
    assert tokens["grant_id"] in files._live_grants()
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER)
    assert tokens["grant_id"] not in files._live_grants()


def test_a_damaged_record_reads_absent_and_is_kept(world) -> None:
    record = _save(world.files, None)
    path = world.files.directory / f"{record['id']}.json"
    path.write_text("{", encoding="utf-8")
    assert world.files.load(record["id"], None) is None
    assert world.files.sweep(lambda: set()) == 0
    assert path.exists()


def test_a_failed_write_leaves_nothing(world, monkeypatch) -> None:
    calls: list[Path] = []
    real = records.atomic_write

    def failing(path, content, **kwargs):
        calls.append(Path(path))
        if len(calls) == 2:
            raise OSError("disk full")
        real(path, content, **kwargs)

    monkeypatch.setattr(records, "atomic_write", failing)
    with pytest.raises(OSError):
        _save(world.files, None)
    assert _stored(world) == []


# ── the spec ─────────────────────────────────────────────────────────────────


def test_the_spec_marks_both_routes_served_for_owner_and_app() -> None:
    quota = ["X-Crew-Quota-Limit", "X-Crew-Quota-Remaining", "X-Crew-Quota-Reset"]
    for operation in (_PATHS[files.PATH]["post"], _PATHS[files.ITEM_PATH]["delete"]):
        assert operation["x-crew-status"] == "available"
        assert operation["x-crew-available-to"] == ["owner", "app"]
        assert operation["x-crew-not-served-yet"] == {"response-headers": quota}
    text = _PATHS[files.PATH]["post"]["description"]
    for phrase in ("10 MiB", "100 KiB", "512 MiB", "file_storage_full", "within an hour"):
        assert phrase in text
