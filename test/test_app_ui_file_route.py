"""Serving an app's UI bundle through a pinned descriptor.

``/apps/{name}/ui/{path}`` serves an app-owned directory, so validate-then-
``FileResponse`` would open the path a SECOND time: the app could swap in a symlink
between the check and that open. The route also admits ``.json`` and ``.mjs``.

Mirrors ``test_app_art_route.py``: 400 on ``..``/absolute/escaping paths, 403 on a
disallowed extension, 404 otherwise, Content-Type by extension, body-less 304s.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from aiohttp import ClientPayloadError, web
from aiohttp.test_utils import TestClient, TestServer

from conftest import make_dir_link, requires_symlinks
from kiro_crew.apps import dev_mode
from kiro_crew.apps import routes as app_routes
from kiro_crew.testing.wait import async_wait_until, await_until, finished

APP = "demo-app"


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/apps/{name}/ui/{path:.*}", app_routes.handle_app_ui_file)
    return app


@pytest.fixture(autouse=True)
def _live_tree_scripts(_floor_monkeypatch):
    """These tests cover serving from the app's folder, which is what the protected
    copy setting turns on or off; the copy itself is covered in test_protected_app_ui."""
    from kiro_crew.apps import protected_app_ui

    _floor_monkeypatch.setattr(protected_app_ui, "enabled", lambda: False)


@pytest.fixture()
def ui_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An installed app carrying one real UI asset per allowed extension."""
    root = tmp_path / "apps"
    ui = root / APP / "ui"
    (ui / "chunks").mkdir(parents=True)
    for ext in sorted(app_routes._ALLOWED_EXTENSIONS):
        (ui / f"asset{ext}").write_bytes(f"bytes-for-{ext}".encode())
    (ui / "chunks" / "lazy.mjs").write_bytes(b"chunk-bytes")
    # An app the gateway installed: the UI route serves its scripts from the copy
    # taken of every installed app (``protected_app_ui``).
    (root / APP / "installed.json").write_text('{"name": "demo-app"}', encoding="utf-8")
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    return ui


async def _get(path: str, **kw: object) -> tuple[int, bytes]:
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(path, **kw)  # type: ignore[arg-type]
        return resp.status, await resp.read()


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", sorted(app_routes._ALLOWED_EXTENSIONS))
async def test_each_allowed_extension_serves_with_its_content_type(ui_root: Path, ext: str) -> None:
    """The happy path, per extension: the pinned open must keep ADMITTING every
    file the old open admitted, with the same Content-Type."""
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/asset{ext}")
        assert resp.status == 200
        assert await resp.read() == f"bytes-for-{ext}".encode()
        assert resp.headers["Content-Type"] == app_routes._CONTENT_TYPES[ext]
        assert resp.headers["Cache-Control"] == "no-cache"


@pytest.mark.asyncio
async def test_a_nested_path_is_served(ui_root: Path) -> None:
    """Vite code-splits into ``chunks/``, so multi-component paths are the
    normal case, not an edge."""
    status, body = await _get(f"/apps/{APP}/ui/chunks/lazy.mjs")
    assert status == 200
    assert body == b"chunk-bytes"


@requires_symlinks
@pytest.mark.asyncio
async def test_a_symlink_at_the_final_NAME_is_refused_even_inside_the_root(
    ui_root: Path,
) -> None:
    """The property that closes the check-to-use swap.

    A link to a legitimate file INSIDE the root is refused too: only the indirection is
    swappable, so the indirection is what is refused.
    """
    real = ui_root / "asset.js"
    assert real.is_file(), "fixture precondition: the link's target is a real asset"
    link = ui_root / "aliased.js"
    link.symlink_to("asset.js")  # inside the root, and a real file
    status, body = await _get(f"/apps/{APP}/ui/aliased.js")
    assert status == 404
    assert b"bytes-for-.js" not in body, "the link's target must not be served"


@requires_symlinks
@pytest.mark.asyncio
async def test_a_mutual_symlink_pair_answers_404(ui_root: Path) -> None:
    """The two-file loop form, which a single-file guard can miss."""
    a = ui_root / "a.css"
    b = ui_root / "b.css"
    a.symlink_to("b.css")
    b.symlink_to("a.css")
    status, _ = await _get(f"/apps/{APP}/ui/a.css")
    assert status == 404


@requires_symlinks
@pytest.mark.asyncio
async def test_an_escaping_symlink_at_the_final_name_keeps_answering_400(
    ui_root: Path, tmp_path: Path
) -> None:
    """The historic contract: an escape answers 400 ``invalid path``. Pinned
    open or not, the status must not drift under the refactor."""
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": true}', encoding="utf-8")
    (ui_root / "escape.json").symlink_to(outside)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/escape.json")
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid path"
        assert b"secret" not in await resp.read()


@pytest.mark.asyncio
async def test_a_symlinked_ANCESTOR_is_refused(ui_root: Path, tmp_path: Path) -> None:
    """A symlinked ANCESTOR is refused by the caller-side containment check.

    ``O_NOFOLLOW`` covers the final NAME and the handler refuses ``..``; ``pin_parent``
    follows a component swapped before the parent was resolved, so this check is what
    catches it. ``make_dir_link`` gives Windows a junction, covering the unpinned branch.
    """
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "app.js").write_bytes(b"outside-bytes")
    make_dir_link(ui_root / "vendor", outside)
    status, body = await _get(f"/apps/{APP}/ui/vendor/app.js")
    assert status == 400
    assert b"outside-bytes" not in body


@pytest.mark.asyncio
async def test_a_LINKED_ui_root_still_serves_under_the_dev_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The legitimate link the hardening must NOT refuse.

    Dev mode links ``ui/`` at the developer's source tree. The root is resolved BEFORE
    containment, and the escape is allowed only by an operator grant record BOUND to this
    resolved root plus the metadata flag; the grant half is exercised for real here.
    """
    root = tmp_path / "apps"
    (root / APP).mkdir(parents=True)
    real = tmp_path / "source-ui"
    real.mkdir()
    (real / "index.mjs").write_bytes(b"dev-bytes")
    make_dir_link(root / APP / "ui", real)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)
    # The operator's half of the grant, bound to the root they approved.
    dev_mode._write_dev_grants({APP: os.path.realpath(real)})
    monkeypatch.setattr(dev_mode, "is_dev_mode", lambda name: name == APP)
    status, body = await _get(f"/apps/{APP}/ui/index.mjs")
    assert status == 200
    assert body == b"dev-bytes"


@pytest.mark.asyncio
async def test_a_live_dev_script_is_opened_under_the_root_that_was_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The root judged for the dev exemption is the root opened, never a re-resolve."""
    from kiro_crew.apps import protected_app_ui

    monkeypatch.setattr(protected_app_ui, "enabled", lambda: True)
    root = tmp_path / "apps"
    (root / APP).mkdir(parents=True)
    real = tmp_path / "source-ui"
    real.mkdir()
    (real / "index.mjs").write_bytes(b"dev-bytes")
    make_dir_link(root / APP / "ui", real)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)
    dev_mode._write_dev_grants({APP: os.path.realpath(real)})
    monkeypatch.setattr(dev_mode, "is_dev_mode", lambda name: name == APP)
    swapped = root / APP / "inside"
    swapped.mkdir()
    (swapped / "index.mjs").write_bytes(b"swapped-in")
    real_realpath = os.path.realpath
    calls = {"n": 0}

    def _swap_after_first(p, *a, **k):  # type: ignore[no-untyped-def]
        out = real_realpath(p, *a, **k)
        if str(p).endswith(f"{APP}/ui") or str(p).endswith(f"{APP}\\ui"):
            calls["n"] += 1
            if calls["n"] > 1:
                return str(swapped)
        return out

    monkeypatch.setattr(app_routes.os.path, "realpath", _swap_after_first)
    status, body = await _get(f"/apps/{APP}/ui/index.mjs")
    assert b"swapped-in" not in body
    assert (status, body) == (200, b"dev-bytes")


@pytest.mark.asyncio
async def test_a_dev_grant_INSIDE_the_install_still_serves_scripts_from_the_copy(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dev-mode root inside the install is the sandbox-writable tree itself: the
    toggle route grants it without the operator's host-side confirmation."""
    from kiro_crew.apps import protected_app_ui

    monkeypatch.setattr(protected_app_ui, "enabled", lambda: True)
    status, _ = await _get(f"/apps/{APP}/ui/asset.mjs")  # the copy is taken
    assert status == 200
    monkeypatch.setattr(dev_mode, "apps_dir", app_routes.apps_dir)
    dev_mode._write_dev_grants({APP: os.path.realpath(ui_root)})
    monkeypatch.setattr(dev_mode, "is_dev_mode", lambda name: name == APP)
    (ui_root / "asset.mjs").write_bytes(b"changed-on-disk")
    status, body = await _get(f"/apps/{APP}/ui/asset.mjs")
    assert status == 200
    assert body == b"bytes-for-.mjs"


@pytest.mark.asyncio
async def test_a_linked_ui_root_WITHOUT_the_grant_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The vector the install-containment check closes: an app SHIPS ``ui`` as
    a link to a credential directory (a git install preserves symlinks), and
    this route bypasses token auth — so without the check, an unauthenticated
    request serves ``config.json`` out of it (``.json`` is in the allowlist),
    laundering a read the app's own sandboxed code is refused."""
    root = tmp_path / "apps"
    (root / APP).mkdir(parents=True)
    outside = tmp_path / "not-the-install"
    outside.mkdir()
    (outside / "config.json").write_bytes(b'{"auths": "CREDENTIAL-BYTES"}')
    make_dir_link(root / APP / "ui", outside)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)  # no sentinel exists
    status, body = await _get(f"/apps/{APP}/ui/config.json")
    assert status == 400
    assert b"CREDENTIAL-BYTES" not in body


@pytest.mark.asyncio
async def test_a_SELF_GRANTED_dev_flag_does_not_authorize_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why the grant is a separate operator record, not metadata-backed.

    The APP can write ``installed.json``, so ``is_dev_mode`` is forced True here (forged
    metadata); with no grant record at the apps ROOT the link is still refused.
    """
    root = tmp_path / "apps"
    (root / APP).mkdir(parents=True)
    outside = tmp_path / "not-the-install"
    outside.mkdir()
    (outside / "config.json").write_bytes(b'{"auths": "CREDENTIAL-BYTES"}')
    make_dir_link(root / APP / "ui", outside)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "is_dev_mode", lambda name: True)  # forged
    status, body = await _get(f"/apps/{APP}/ui/config.json")
    assert status == 400
    assert b"CREDENTIAL-BYTES" not in body


@pytest.mark.asyncio
async def test_the_reconciled_sentinel_alone_does_not_authorize_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart-laundering vector: sentinel != grant.

    The startup reconcile builds the WATCH sentinel from app-writable ``installed.json``,
    so a forged flag gets the name in. Sentinel + forged metadata + no grant record: the
    out-of-install ui root is still refused.
    """
    root = tmp_path / "apps"
    (root / APP).mkdir(parents=True)
    outside = tmp_path / "not-the-install"
    outside.mkdir()
    (outside / "config.json").write_bytes(b'{"auths": "CREDENTIAL-BYTES"}')
    make_dir_link(root / APP / "ui", outside)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)
    dev_mode._write_dev_sentinel({APP})  # what the restart reconcile rebuilds
    monkeypatch.setattr(dev_mode, "is_dev_mode", lambda name: True)  # forged
    status, body = await _get(f"/apps/{APP}/ui/config.json")
    assert status == 400
    assert b"CREDENTIAL-BYTES" not in body


@pytest.mark.asyncio
async def test_a_symlinked_INSTALL_ENTRY_cannot_vouch_for_its_own_containment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The containment anchor is the resolved apps ROOT + the literal name.

    Resolving through the install entry lets a linked entry vouch for itself (its target
    reads as "inside the install"), and two realpath calls could be raced. With the
    literal-name anchor it takes the grant path and is refused without a grant.
    """
    root = tmp_path / "apps"
    root.mkdir()
    outside = tmp_path / "not-the-install"
    (outside / "ui").mkdir(parents=True)
    (outside / "ui" / "config.json").write_bytes(b'{"auths": "CREDENTIAL-BYTES"}')
    # The app's install-dir ENTRY is itself a link to the outside tree.
    make_dir_link(root / APP, outside)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)
    status, body = await _get(f"/apps/{APP}/ui/config.json")
    assert status == 400
    assert b"CREDENTIAL-BYTES" not in body


@pytest.mark.asyncio
async def test_a_grant_bound_to_a_DIFFERENT_root_does_not_authorize_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The grant covers ONE resolved root — the one the operator approved.

    The current resolved root must EQUAL the granted root. Here ``ui`` is repointed at a
    credential directory after the grant, and the credential bytes never leak.
    """
    root = tmp_path / "apps"
    (root / APP).mkdir(parents=True)
    approved = tmp_path / "approved-source"
    approved.mkdir()
    outside = tmp_path / "not-the-install"
    outside.mkdir()
    (outside / "config.json").write_bytes(b'{"auths": "CREDENTIAL-BYTES"}')
    # ui points at the credential dir, but the grant binds the approved tree.
    make_dir_link(root / APP / "ui", outside)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(dev_mode, "apps_dir", lambda: root)
    dev_mode._write_dev_grants({APP: os.path.realpath(approved)})
    monkeypatch.setattr(dev_mode, "is_dev_mode", lambda name: True)
    status, body = await _get(f"/apps/{APP}/ui/config.json")
    assert status == 400
    assert b"CREDENTIAL-BYTES" not in body


@pytest.mark.asyncio
async def test_the_windows_branch_validates_the_OPENED_descriptor_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name-based reparse probe leaves a probe-to-open window; the
    descriptor's own final path is the race-free witness. Simulate a swap that
    beat the probe: the opened descriptor's real path resolves OUTSIDE the
    root — refused, even though every name-based check passed."""
    root = tmp_path / "apps"
    ui = root / APP / "ui"
    ui.mkdir(parents=True)
    (ui / "app.js").write_bytes(b"const x = 1\n")
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(app_routes, "supports_pinned_walk", lambda: False)
    monkeypatch.setattr(
        app_routes, "fd_real_path", lambda fd: str(tmp_path / "elsewhere" / "app.js")
    )
    status, body = await _get(f"/apps/{APP}/ui/app.js")
    assert status == 404
    assert b"const x" not in body


@pytest.mark.asyncio
async def test_the_windows_branch_fails_closed_when_the_fd_path_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the no-pinned-walk branch the descriptor is the only trustworthy
    witness: if its final path cannot be read, refuse rather than serve."""
    root = tmp_path / "apps"
    ui = root / APP / "ui"
    ui.mkdir(parents=True)
    (ui / "app.js").write_bytes(b"const x = 1\n")
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    monkeypatch.setattr(app_routes, "supports_pinned_walk", lambda: False)
    monkeypatch.setattr(app_routes, "fd_real_path", lambda fd: None)
    status, _body = await _get(f"/apps/{APP}/ui/app.js")
    assert status == 404


@pytest.mark.asyncio
async def test_an_unchanged_file_revalidates_to_a_bodyless_304(ui_root: Path) -> None:
    """Buffered bytes must not cost a full 200 per load: ``no-cache`` means the
    browser revalidates every time, so the validator — derived from the
    DESCRIPTOR the bytes were read from, not a second stat — answers
    If-None-Match with a body-less 304."""
    async with TestClient(TestServer(_make_app())) as client:
        first = await client.get(f"/apps/{APP}/ui/asset.js")
        assert first.status == 200
        etag = first.headers["ETag"]
        assert etag
        again = await client.get(f"/apps/{APP}/ui/asset.js", headers={"If-None-Match": etag})
        assert again.status == 304
        assert await again.read() == b"", "a 304 carries no body"


@pytest.mark.asyncio
async def test_if_modified_since_still_revalidates_to_304(ui_root: Path) -> None:
    """``FileResponse`` answered If-Modified-Since, so clients that revalidate
    by date (no ETag support) must keep getting their 304 after the refactor."""
    async with TestClient(TestServer(_make_app())) as client:
        first = await client.get(f"/apps/{APP}/ui/asset.js")
        assert first.status == 200
        last_modified = first.headers["Last-Modified"]
        assert last_modified
        again = await client.get(
            f"/apps/{APP}/ui/asset.js", headers={"If-Modified-Since": last_modified}
        )
        assert again.status == 304
        assert await again.read() == b""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header_fmt",
    [
        'W/"{etag}"',  # RFC 7232 §3.2: If-None-Match uses the WEAK comparison
        '"unrelated", "{etag}"',  # a list containing the current tag
        "*",  # any current representation
    ],
)
async def test_non_trivial_if_none_match_forms_still_revalidate(
    ui_root: Path, header_fmt: str
) -> None:
    """A raw string-equality check missed every one of these and re-sent the
    full body; the parsed accessor applies RFC 7232 semantics."""
    async with TestClient(TestServer(_make_app())) as client:
        first = await client.get(f"/apps/{APP}/ui/asset.js")
        assert first.status == 200
        etag = first.headers["ETag"].strip('"')
        again = await client.get(
            f"/apps/{APP}/ui/asset.js",
            headers={"If-None-Match": header_fmt.format(etag=etag)},
        )
        assert again.status == 304
        assert await again.read() == b""


@pytest.mark.asyncio
async def test_a_non_matching_etag_gets_the_full_body(ui_root: Path) -> None:
    """The mirror: revalidation must not 304 a changed representation."""
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(
            f"/apps/{APP}/ui/asset.js", headers={"If-None-Match": '"stale-tag"'}
        )
        assert resp.status == 200
        assert await resp.read() == b"bytes-for-.js"


@pytest.mark.asyncio
async def test_a_file_over_the_size_ceiling_is_refused(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bytes are held rather than streamed, so without a cap an app could
    make the gateway buffer whatever it ships."""
    monkeypatch.setattr(app_routes, "_UI_MAX_BYTES", 64)
    (ui_root / "big.js").write_bytes(b"x" * 65)
    status, _ = await _get(f"/apps/{APP}/ui/big.js")
    assert status == 404, "over the ceiling is not servable, same answer as missing"


@pytest.mark.asyncio
async def test_a_file_at_exactly_the_ceiling_is_served(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mirror: the ceiling is a bound, not an off-by-one."""
    monkeypatch.setattr(app_routes, "_UI_MAX_BYTES", 64)
    (ui_root / "exact.js").write_bytes(b"x" * 64)
    status, body = await _get(f"/apps/{APP}/ui/exact.js")
    assert status == 200
    assert body == b"x" * 64


@pytest.mark.asyncio
async def test_a_HARDLINK_alias_is_refused(ui_root: Path, tmp_path: Path) -> None:
    """The one alias ``O_NOFOLLOW`` cannot see: a hardlink shares its target's
    inode, so ``is_symlink()`` is False, ``realpath`` yields the alias's OWN
    name (containment passes), and there is no link for the pinned open to
    refuse. ``st_nlink`` on the DESCRIPTOR is the only signal."""
    outside = tmp_path / "not-ui-at-all"
    outside.write_bytes(b"SENSITIVE-BYTES")
    alias = ui_root / "aliased-asset.js"
    os.link(outside, alias)  # a HARDLINK, not a symlink
    assert not alias.is_symlink(), "precondition: no symlink guard can see this"
    assert alias.stat().st_nlink == 2, "precondition: the alias is a second name"
    status, body = await _get(f"/apps/{APP}/ui/aliased-asset.js")
    assert status == 404
    assert b"SENSITIVE-BYTES" not in body


@pytest.mark.asyncio
async def test_an_ordinary_single_link_file_is_still_served(ui_root: Path) -> None:
    """The mirror: the nlink gate must not refuse a normal asset."""
    assert (ui_root / "asset.js").stat().st_nlink == 1
    status, body = await _get(f"/apps/{APP}/ui/asset.js")
    assert status == 200
    assert body == b"bytes-for-.js"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX-only")
@pytest.mark.asyncio
async def test_a_FIFO_does_not_hang_the_request(ui_root: Path) -> None:
    """Why the flags carry ``O_NONBLOCK``: opening a FIFO blocks until a writer
    appears, and this handler runs inside ``asyncio.to_thread``, so a shipped
    FIFO would park a thread-pool worker forever. If this test ever hangs
    rather than failing, that IS the regression."""
    os.mkfifo(ui_root / "piped.js")
    status, _ = await finished(_get(f"/apps/{APP}/ui/piped.js"), "the FIFO request", timeout=10)
    assert status == 404, "a FIFO is not a plain file, so it is not servable"


@pytest.mark.asyncio
async def test_a_DIRECTORY_with_an_allowed_extension_is_refused(ui_root: Path) -> None:
    """The other non-regular shape: a directory opens fine under ``O_RDONLY``,
    so ``S_ISREG`` on the descriptor is what refuses it."""
    (ui_root / "adir.js").mkdir()
    status, _ = await _get(f"/apps/{APP}/ui/adir.js")
    assert status == 404


def test_a_NUL_in_the_final_name_is_refused_at_the_resolver(ui_root: Path) -> None:
    """``os.open`` raises ``ValueError`` — never an OSError — for a name the OS
    cannot encode, and such a name survives the earlier checks (the extension
    allowlist reads the suffix AFTER the bad byte, and containment resolves the
    PARENT). Asserted at the resolver because a NUL does not survive the HTTP
    round trip."""
    assert app_routes._open_ui_file(APP, "bad\x00.js") in ("invalid", "not_found")


def test_a_NUL_in_the_app_name_is_refused_not_raised(ui_root: Path) -> None:
    """Resolving the ui root raises ``ValueError`` for a name with a NUL on POSIX; the
    resolver refuses it (400 or 404, as before scripts could be served from a copy)
    instead of letting the request end as a 500."""
    assert app_routes._open_ui_file("demo\x00", "asset.css") in ("invalid", "not_found")
    assert app_routes._open_ui_file("demo\x00", "index.mjs") in ("invalid", "not_found")


def test_the_windows_branch_also_refuses_an_unencodable_name(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The no-pinned-walk branch needs its own coverage on a POSIX runner —
    ``supports_pinned_walk()`` is True here, so nothing above exercises it."""
    monkeypatch.setattr(app_routes, "supports_pinned_walk", lambda: False)
    assert app_routes._open_ui_file(APP, "bad\x00.js") in ("invalid", "not_found")


def test_the_windows_branch_still_serves_a_normal_file(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And it must still WORK — a branch that refuses everything would pass the
    test above while breaking the route on the platform it exists for."""
    monkeypatch.setattr(app_routes, "supports_pinned_walk", lambda: False)
    out = app_routes._open_ui_file(APP, "asset.js")
    assert isinstance(out, tuple)
    fd, st = out
    try:
        assert os.read(fd, st.st_size) == b"bytes-for-.js"
    finally:
        os.close(fd)


@pytest.mark.asyncio
async def test_a_multi_chunk_file_streams_complete_and_bounded(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The OOM-class fix: the body is STREAMED from the validated descriptor,
    so per-request memory is one chunk, not the file. Forcing a tiny chunk
    proves the loop reassembles a multi-chunk body byte-for-byte with the
    right Content-Length."""
    monkeypatch.setattr(app_routes, "_UI_STREAM_CHUNK", 7)  # force many chunks
    payload = bytes(range(256)) * 13  # 3328 bytes, not chunk-aligned
    (ui_root / "big-ish.js").write_bytes(payload)
    async with TestClient(TestServer(_make_app())) as client:
        # Identity: the gzip path has no Content-Length (see the gzip tests below).
        resp = await client.get(
            f"/apps/{APP}/ui/big-ish.js", headers={"Accept-Encoding": "identity"}
        )
        assert resp.status == 200
        assert resp.headers["Content-Length"] == str(len(payload))
        assert await resp.read() == payload


async def _free_permits() -> int:
    """How many `_UI_STREAM_SEMAPHORE` permits can be taken right now.

    Takes permits only while acquisition cannot block, hands them all back, and
    reports the count, so a test can assert the route left nothing behind."""
    taken = 0
    while not app_routes._UI_STREAM_SEMAPHORE.locked():
        await app_routes._UI_STREAM_SEMAPHORE.acquire()
        taken += 1
    for _ in range(taken):
        app_routes._UI_STREAM_SEMAPHORE.release()
    return taken


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_a_client_that_stops_reading_releases_its_permit(ui_root: Path, method: str) -> None:
    """The head-of-line fix. The write loop is bounded by wall clock, so a
    client that stops accepting bytes cannot hold a `_UI_STREAM_SEMAPHORE`
    permit (and its descriptor) for as long as it stays connected. This route
    bypasses token auth, so 8 such clients would otherwise wedge every app UI
    on the host. A `write` that never completes is exactly what a socket whose
    peer stopped draining it does."""
    payload = b"y" * 4096
    (ui_root / "stalled.js").write_bytes(payload)

    async def _never_drains(self: web.StreamResponse, data: bytes) -> None:
        await asyncio.sleep(3600)

    async def _never_finishes(self: web.StreamResponse, data: bytes = b"") -> None:
        # aiohttp runs its own `write_eof` after the handler returns. Toward a
        # peer that accepts nothing that call cannot complete either, so the
        # abort inside the route is the only thing that can end the connection
        # — which is what makes this test tell the abort apart from merely
        # disabling keep-alive.
        await asyncio.sleep(3600)

    torn_down = asyncio.Event()
    watchers: list[asyncio.Task[None]] = []

    async def _watch(transport: asyncio.Transport) -> None:
        await async_wait_until(transport.is_closing)
        torn_down.set()

    async def _watched_route(request: web.Request) -> web.StreamResponse:
        # Observed from a task of its own: the abort cancels the request task,
        # so anything placed after the handler call never runs.
        transport = request.transport
        assert transport is not None
        watchers.append(asyncio.create_task(_watch(transport)))
        return await app_routes.handle_app_ui_file(request)

    watched = web.Application()
    watched.router.add_get("/apps/{name}/ui/{path:.*}", _watched_route)
    with pytest.MonkeyPatch.context() as mp:
        # The route budgets whatever the resolver hands it, and
        # `asyncio.timeout` takes a float, so a sub-second deadline keeps this
        # test fast. The operator-facing range is [5, 600]; that binding is
        # covered by `test_the_configured_deadline_is_what_the_route_enforces`.
        mp.setattr(app_routes, "_ui_stream_timeout_secs", lambda: 0.25)
        mp.setattr(web.StreamResponse, "write", _never_drains)
        mp.setattr(web.StreamResponse, "write_eof", _never_finishes)
        async with TestClient(TestServer(watched)) as client:
            resp = await client.request(
                method, f"/apps/{APP}/ui/stalled.js", headers={"Accept-Encoding": "identity"}
            )
            assert resp.status == 200
            try:
                await await_until(
                    torn_down,
                    what="the stalled connection being torn down",
                    timeout=5,  # flake-ok: 20x the 0.25 s deadline; a later teardown frees it too
                )
            finally:
                for watcher in watchers:
                    watcher.cancel()
            # A HEAD has no body to cut short, but its `write_eof` waits on the
            # peer too, so the deadline must cover it. Checked while the client
            # still holds the connection: its close would also end the handler.
            assert await _free_permits() == 8
            if method == "GET":
                # Headers are sent before the loop, so the abandoned write shows
                # up as a body that cannot satisfy the announced Content-Length.
                with pytest.raises(ClientPayloadError):
                    await resp.read()

    assert await _free_permits() == 8
    async with TestClient(TestServer(_make_app())) as client:
        ok = await client.get(f"/apps/{APP}/ui/stalled.js")
        assert ok.status == 200
        assert await ok.read() == payload


def _patch_agent_config(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    """Make the config source hand the route's resolver *value* for the knob."""
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        staticmethod(
            lambda: SimpleNamespace(agent=SimpleNamespace(apps_ui_stream_timeout_secs=value))
        ),
    )


def test_the_resolver_hands_back_the_operators_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_agent_config(monkeypatch, 45)
    assert app_routes._ui_stream_timeout_secs() == 45


@pytest.mark.parametrize("value", [None, "60", True, 0, -1, 4.5])
def test_a_deadline_that_is_not_positive_seconds_falls_back(
    value: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loader clamps the operator's value, so anything unusable arriving here
    came from a config object built without it. The fallback is a WORKING
    deadline: no deadline is the head-of-line wedge this route bounds."""
    _patch_agent_config(monkeypatch, value)
    assert app_routes._ui_stream_timeout_secs() == 30


def test_an_unreadable_config_keeps_the_default_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A config that cannot be loaded must not remove the deadline."""
    from kiro_crew.config.loader import KiroCrewConfig

    def _boom() -> object:
        raise OSError("config.json is unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(_boom))
    assert app_routes._ui_stream_timeout_secs() == app_routes._UI_STREAM_TIMEOUT_DEFAULT == 30


@pytest.mark.asyncio
async def test_the_configured_deadline_is_what_the_route_enforces(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``agent.apps_ui_stream_timeout_secs`` is the deadline the body phase runs
    under. The operator's value is patched at the CONFIG source rather than at a
    module constant, so this also fails if the route resolves the deadline once
    at import: the value is read per request precisely so an edit applies without
    a gateway restart."""
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections import AgentConfig

    budgeted: list[float | None] = []

    class _RecordingAsyncio:
        """Delegates every attribute to the real ``asyncio``, recording only the
        deadline the route asks ``asyncio.timeout`` for."""

        def __getattr__(self, name: str) -> object:
            return getattr(asyncio, name)

        def timeout(self, delay: float | None) -> object:
            budgeted.append(delay)
            return asyncio.timeout(delay)

    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        staticmethod(lambda: SimpleNamespace(agent=AgentConfig(apps_ui_stream_timeout_secs=5))),
    )
    monkeypatch.setattr(app_routes, "asyncio", _RecordingAsyncio())
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/asset.js")
        assert resp.status == 200
        assert await resp.read() == b"bytes-for-.js"
    assert budgeted == [5]
    assert await _free_permits() == 8


@pytest.mark.asyncio
async def test_a_served_request_hands_back_every_permit(ui_root: Path) -> None:
    """The deadline must not cost the ordinary path anything: a file served to
    a client that reads it still answers 200 with the whole body, and the route
    holds no permit once the response is done."""
    payload = bytes(range(256)) * 9
    (ui_root / "served.js").write_bytes(payload)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(
            f"/apps/{APP}/ui/served.js", headers={"Accept-Encoding": "identity"}
        )
        assert resp.status == 200
        assert resp.headers["Content-Length"] == str(len(payload))
        assert await resp.read() == payload
    assert await _free_permits() == 8


@pytest.mark.asyncio
async def test_the_response_neuters_a_navigated_document(ui_root: Path) -> None:
    """The allowlist admits ``.svg`` and the Content-Type comes from the
    EXTENSION, so a top-level navigation to this URL must not become a scripted
    document on the dashboard's origin. Response CSP does not apply to
    subresource loads, so app module/style/img fetches are unaffected."""
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/asset.svg")
        assert resp.status == 200
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "sandbox" in csp, csp
        assert "default-src 'none'" in csp, csp
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"


# --- gzip --------------------------------------------------------------------
#
# A self-bundled link-preview entry can be megabytes of JavaScript. Sent raw over
# a slow remote link it outlasts the frame's ready deadline, the frame is torn
# down mid-download, and the half-read module is never cached, so every hover
# fails the same way. Text files go gzip-encoded when the client accepts it.


def _bundle(size: int = 64 * 1024) -> bytes:
    """Compressible, not trivially so: JavaScript-like repeated source."""
    line = b"export function f%d(a, b) { return a.map((x) => x * b).filter(Boolean); }\n"
    out = b"".join(line % i for i in range(size // 60))
    return out[:size]


@pytest.mark.asyncio
async def test_a_large_module_is_sent_gzip_encoded_when_accepted(ui_root: Path) -> None:
    payload = _bundle()
    (ui_root / "entry.mjs").write_bytes(payload)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "gzip"})
        assert resp.status == 200
        assert resp.headers["Content-Encoding"] == "gzip"
        assert "Content-Length" not in resp.headers, "a gzip body's length is not known up front"
        assert resp.headers["ETag"].endswith(
            '-gz"'
        ), "the encoded bytes are their own representation"
        assert "Accept-Encoding" in resp.headers["Vary"]
        assert "Origin" in resp.headers["Vary"]
        assert resp.headers["Cache-Control"] == "no-cache"
        assert await resp.read() == payload, "decoded, the body is the file byte for byte"


@pytest.mark.asyncio
async def test_the_gzip_body_is_actually_smaller_on_the_wire(ui_root: Path) -> None:
    payload = _bundle()
    (ui_root / "entry.mjs").write_bytes(payload)
    async with TestClient(TestServer(_make_app()), auto_decompress=False) as client:
        resp = await client.get(f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "gzip"})
        wire = await resp.read()
    import gzip as _gzip

    assert len(wire) < len(payload) // 4
    assert _gzip.decompress(wire) == payload


@pytest.mark.asyncio
async def test_a_multi_chunk_gzip_body_is_complete(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many tiny reads, each fed to one compressor: the stream must still be
    one valid gzip member holding the whole file."""
    monkeypatch.setattr(app_routes, "_UI_STREAM_CHUNK", 7)
    payload = _bundle(5000)
    (ui_root / "entry.mjs").write_bytes(payload)
    status, body = await _get(f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "gzip"})
    assert status == 200
    assert body == payload


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", ["identity", "gzip;q=0", "br", ""])
async def test_a_client_that_does_not_accept_gzip_gets_identity(ui_root: Path, accept: str) -> None:
    payload = _bundle()
    (ui_root / "entry.mjs").write_bytes(payload)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": accept})
        assert resp.status == 200
        assert "Content-Encoding" not in resp.headers
        assert resp.headers["Content-Length"] == str(len(payload))
        assert not resp.headers["ETag"].endswith('-gz"')
        assert "Accept-Encoding" in resp.headers["Vary"], "the type is compressible either way"
        assert await resp.read() == payload


@pytest.mark.asyncio
async def test_an_image_and_a_small_file_are_never_gzipped(ui_root: Path) -> None:
    (ui_root / "big.png").write_bytes(b"\x89PNG" + b"\x00" * 8192)
    async with TestClient(TestServer(_make_app())) as client:
        img = await client.get(f"/apps/{APP}/ui/big.png", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in img.headers, "already-compressed types go as they are"
        assert img.headers["Vary"] == "Origin"
        small = await client.get(f"/apps/{APP}/ui/asset.js", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in small.headers, "under the floor the header costs more"
        assert await small.read() == b"bytes-for-.js"


@pytest.mark.asyncio
async def test_a_gzip_representation_revalidates_to_304_on_its_own_etag(ui_root: Path) -> None:
    """The second hover's frame: an unchanged module is a body-less 304."""
    (ui_root / "entry.mjs").write_bytes(_bundle())
    gz = {"Accept-Encoding": "gzip"}
    async with TestClient(TestServer(_make_app())) as client:
        first = await client.get(f"/apps/{APP}/ui/entry.mjs", headers=gz)
        etag = first.headers["ETag"]
        again = await client.get(f"/apps/{APP}/ui/entry.mjs", headers={**gz, "If-None-Match": etag})
        assert again.status == 304
        assert await again.read() == b""
        # The identity tag names other bytes, so it does not validate the gzip ones.
        plain = await client.get(
            f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "identity"}
        )
        cross = await client.get(
            f"/apps/{APP}/ui/entry.mjs", headers={**gz, "If-None-Match": plain.headers["ETag"]}
        )
        assert cross.status == 200
        assert cross.headers["Content-Encoding"] == "gzip"


@pytest.mark.asyncio
async def test_the_null_origin_still_gets_its_cors_answer_on_the_gzip_path(ui_root: Path) -> None:
    """A link-preview frame imports the module from an opaque origin."""
    (ui_root / "entry.mjs").write_bytes(_bundle())
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(
            f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "gzip", "Origin": "null"}
        )
        assert resp.headers["Content-Encoding"] == "gzip"
        assert resp.headers["Access-Control-Allow-Origin"] == "null"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("gzip", True),
        ("gzip, deflate, br", True),
        ("br;q=1.0, gzip;q=0.8", True),
        ("*", True),
        ("GZIP", True),
        ("gzip;q=0", False),
        ("gzip;q=0.0", False),
        ("gzip;q=junk", False),
        ("gzip;q=0, *;q=1", False),
        ("*;q=1, gzip;q=0", False),
        ("*;q=0", False),
        ("*;q=0, gzip", True),
        ("identity", False),
        ("br", False),
        ("", False),
    ],
)
def test_accept_encoding_is_read_by_token_and_weight(header: str, expected: bool) -> None:
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.apps.routes_static import _accepts_gzip

    req = make_mocked_request("GET", "/", headers={"Accept-Encoding": header} if header else {})
    assert _accepts_gzip(req) is expected


@pytest.mark.asyncio
async def test_a_file_truncated_mid_stream_never_completes_a_gzip_body(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild can truncate the file under the open descriptor. The identity
    path's Content-Length exposes the short read; a chunked gzip body has none,
    so the route must drop the connection rather than finish a valid gzip member
    holding only a prefix of the module."""
    from kiro_crew.apps import routes_static

    payload = _bundle(8192)
    (ui_root / "entry.mjs").write_bytes(payload)
    monkeypatch.setattr(app_routes, "_UI_STREAM_CHUNK", 1024)
    real_read = routes_static.os.read
    reads = {"n": 0}

    def _shrinking_read(fd: int, n: int) -> bytes:
        reads["n"] += 1
        return real_read(fd, n) if reads["n"] == 1 else b""

    monkeypatch.setattr(routes_static.os, "read", _shrinking_read)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "gzip"})
        assert resp.status == 200
        assert resp.headers["Content-Encoding"] == "gzip"
        with pytest.raises(ClientPayloadError):
            await resp.read()


@pytest.mark.asyncio
async def test_a_file_truncated_mid_stream_closes_an_identity_body(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The identity body announced the whole length, so a short one must close its
    connection: kept alive, the client waits for bytes that never come."""
    from kiro_crew.apps import routes_static
    from kiro_crew.testing.wait import default_timeout

    payload = _bundle(8192)
    (ui_root / "entry.mjs").write_bytes(payload)
    monkeypatch.setattr(app_routes, "_UI_STREAM_CHUNK", 1024)
    real_read = routes_static.os.read
    reads = {"n": 0}

    def _shrinking_read(fd: int, n: int) -> bytes:
        reads["n"] += 1
        return real_read(fd, n) if reads["n"] == 1 else b""

    monkeypatch.setattr(routes_static.os, "read", _shrinking_read)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(
            f"/apps/{APP}/ui/entry.mjs", headers={"Accept-Encoding": "identity"}
        )
        assert resp.status == 200
        assert resp.content_length == len(payload)
        # Bounded: a kept-alive connection leaves the read waiting forever.
        try:
            await asyncio.wait_for(resp.read(), timeout=default_timeout())
            outcome = "complete body"
        except ClientPayloadError:
            outcome = "closed short"
        except TimeoutError:
            outcome = "left open"
        assert outcome == "closed short"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "encoded",
    [
        "%5C%5Chost.invalid%5Cshare%5Cx.js",  # \\host\share\x.js: UNC, drops the ui root
        "%5C%5C%3F%5CUNC%5Chost.invalid%5Cshare%5Cx.js",  # \\?\UNC\host\share\x.js
        "chunks%5Cx.js",  # any backslash
        "C%3A/Windows/x.js",  # a drive drops the ui root too
        "asset.js%3Azone",  # an NTFS stream name
    ],
)
async def test_a_backslash_or_colon_path_is_refused_before_any_filesystem_call(
    ui_root: Path, monkeypatch: pytest.MonkeyPatch, encoded: str
) -> None:
    """On Windows the join and the resolve of a UNC name open SMB to its host."""
    reached: list[str] = []

    def tripwire(name: str, file_path: str) -> str:
        reached.append(file_path)
        return "not_found"

    monkeypatch.setattr(app_routes, "_open_ui_file", tripwire)
    status, _ = await _get(f"/apps/{APP}/ui/{encoded}")
    assert status == 400
    assert reached == []


@pytest.mark.asyncio
async def test_a_forward_slash_asset_still_serves_beside_the_screen(ui_root: Path) -> None:
    status, body = await _get(f"/apps/{APP}/ui/chunks/lazy.mjs")
    assert status == 200
    assert body == b"chunk-bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize("gzip", [False, True])
async def test_head_sends_headers_without_a_body(ui_root: Path, gzip: bool) -> None:
    """HEAD answers with the GET headers and no body bytes, plain or gzip.

    aiohttp drops a HEAD body only for ``web.Response``; this route streams, so
    any body it writes reaches the socket and a keep-alive client reads it as
    the start of its next response. Two requests on one raw connection show it.
    """
    payload = _bundle()
    (ui_root / "entry.mjs").write_bytes(payload)
    encoding = "Accept-Encoding: gzip\r\n" if gzip else "Accept-Encoding: identity\r\n"
    target = f"/apps/{APP}/ui/chunks/lazy.mjs"
    requests = (
        f"HEAD /apps/{APP}/ui/entry.mjs HTTP/1.1\r\nHost: t\r\n{encoding}\r\n"
        f"GET {target} HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n"
    ).encode()
    async with TestClient(TestServer(_make_app())) as client:
        reader, writer = await asyncio.open_connection(client.host, client.port)
        try:
            writer.write(requests)
            await writer.drain()
            raw = await finished(reader.read(-1), "the HEAD then GET exchange")
        finally:
            writer.close()
    head_headers, sep, rest = raw.partition(b"\r\n\r\n")
    assert sep, raw
    assert head_headers.startswith(b"HTTP/1.1 200 ")
    assert (b"Content-Encoding: gzip" in head_headers) is gzip
    assert rest.startswith(b"HTTP/1.1 200 "), rest[:16]
    assert rest.endswith(b"chunk-bytes")
