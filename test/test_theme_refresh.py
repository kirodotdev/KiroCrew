"""Refresh an installed theme pack from the source its install recorded.

Covers the source record (``dashboard/theme_sources.py``: where it lives, what
it holds, who writes and removes it), the list's ``refreshable`` /
``install_source`` fields, and ``POST /api/themes/{slug}/refresh``: the happy
paths for a local folder and a GitHub repo (stubbed and against a real local
git repository), the refusals, and that a refusal leaves the installed pack and
its record exactly as they were. ``KIROCREW_HOME`` points at ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from git_maintenance_helpers import GIT_MAINTENANCE_OFF_CONFIG, git_maintenance_off_entries
from theme_install_helpers import _VALID_VARS, _write

import kiro_crew.platform.governance_profiles as gov_mod
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.handlers import themes as th
from kiro_crew.dashboard.server import _MIXED_INTERNAL_API_PATHS, _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.token_auth import internal_path_matches
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SHA_A = "a" * 40
_SHA_B = "b" * 40

# Records whose fields hold the wrong JSON type. An unhashable ``type`` raised a
# TypeError on set membership; a boolean or float ``schema`` compared equal to 1.
_DIGEST = "0" * 64


def _rec(**fields: Any) -> str:
    """A record's JSON: *fields*, plus a well-formed ``content_sha256`` unless given, so
    each malformed case below fails on the one field it names and nothing else."""
    return json.dumps({"content_sha256": _DIGEST, **fields})


_WRONGLY_TYPED_RECORDS = [
    _rec(schema=1, slug="lcars", type=[], path="/x"),
    _rec(schema=1, slug="lcars", type={}, path="/x"),
    _rec(schema=True, slug="lcars", type="local", path="/x"),
    _rec(schema=1.0, slug="lcars", type="local", path="/x"),
    _rec(schema=1, slug=["lcars"], type="local", path="/x"),
    _rec(schema=1, slug="lcars", type="local", path=["/x"]),
    _rec(schema=1, slug="lcars", type="github", url={"u": 1}),
]
# Records whose digest is missing or not what snapshot_digest writes (64 lower-case
# hex digits). Refresh compares the digest when a commit is missing, so one of these
# would make an unchanged folder read as "Updated".
_BAD_DIGEST_RECORDS = [
    _rec(schema=1, slug="lcars", type="local", path="/x", content_sha256=None),
    _rec(schema=1, slug="lcars", type="local", path="/x", content_sha256=""),
    _rec(schema=1, slug="lcars", type="local", path="/x", content_sha256="abc"),
    _rec(schema=1, slug="lcars", type="local", path="/x", content_sha256="A" * 64),
    _rec(schema=1, slug="lcars", type="local", path="/x", content_sha256=7),
    json.dumps({"schema": 1, "slug": "lcars", "type": "local", "path": "/x"}),
]
# The same for ``commit``: refresh compares two commits when both are present, so a
# commit ``git rev-parse HEAD`` could not have printed must not read either.
_BAD_COMMIT_RECORDS = [
    _rec(schema=1, slug="lcars", type="local", path="/x", commit=""),
    _rec(schema=1, slug="lcars", type="local", path="/x", commit="main"),
    _rec(schema=1, slug="lcars", type="local", path="/x", commit="A" * 40),
    _rec(schema=1, slug="lcars", type="local", path="/x", commit="a" * 39),
]


def _pack(root: Path, *, slug: str = "lcars", name: str = "LCARS", accent: str = "#3366ff") -> Path:
    """A valid Level-0 pack at ``root`` whose dark accent is ``accent``."""
    root.mkdir(parents=True, exist_ok=True)
    _write(
        root / "theme.json",
        {"slug": slug, "name": name, "emoji": "🖖", "level": 0, "formatVersion": 1},
    )
    variables = json.loads(json.dumps(_VALID_VARS))
    variables["dark"]["--accent"] = accent
    _write(root / "variables.json", variables)
    return root


def _accent(themes_dir: Path, slug: str = "lcars") -> str:
    data = json.loads((themes_dir / slug / "variables.json").read_text("utf-8"))
    return str(data["dark"]["--accent"])


def _record_file(themes_dir: Path, slug: str = "lcars") -> Path:
    return themes_dir / ".sources" / f"{slug}.json"


def _prior_file(themes_dir: Path, slug: str = "lcars") -> Path:
    """Where a promotion sets the old record aside (and a crash can leave it)."""
    return themes_dir / ".sources" / f"{slug}.json.prior"


def _record(themes_dir: Path, slug: str = "lcars") -> dict[str, Any]:
    return json.loads(_record_file(themes_dir, slug).read_text("utf-8"))


@pytest.fixture
def themes_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "crew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    d = home / "themes"
    d.mkdir()
    assert os.path.realpath(str(th._themes_dir())) == os.path.realpath(str(d))
    return d


class _Allowed:
    permitted = True
    rule = "capabilities.theme_install"
    layer = "standalone"
    reason = ""


@pytest.fixture
def allow_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gov_mod, "governance_permits", lambda *a, **k: _Allowed())


@pytest.fixture
def github_stub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """``_clone_github`` copies ``state["repo"]``; the commit resolver answers ``state["commit"]``."""
    state: dict[str, Any] = {"repo": tmp_path / "upstream", "commit": _SHA_A, "fail": None}

    def _clone(url: str, dest: Path) -> str | None:
        state.setdefault("urls", []).append(url)
        if state["fail"]:
            return str(state["fail"])
        shutil.copytree(state["repo"], dest)
        return None

    monkeypatch.setattr(th, "_clone_github", _clone)
    monkeypatch.setattr(th, "_resolve_clone_commit", lambda clone: state["commit"])
    return state


_OWNER = "U0OWNER"


@pytest.fixture
def owner_subject() -> Iterator[str]:
    """A configured owner, so a dashboard session can be told apart from the owner's."""
    from kiro_crew.shared_crew import owner, people

    people.reset_for_tests()
    owner.set_owner_subject(_OWNER)
    try:
        yield _OWNER
    finally:
        people.reset_for_tests()


async def _call(
    method: str,
    path: str,
    *,
    body: Any = None,
    raw: bytes | None = None,
    user: str | None = None,
    headers: dict[str, str] | None = None,
    app_claim: str = "",
) -> tuple[int, dict]:
    """Call the theme routes; ``user`` makes the caller that dashboard session
    (``app_claim`` set: an app token acting for that user)."""
    middlewares: list[Any] = []
    if user is not None:

        @web.middleware
        async def _as_dashboard_user(request: web.Request, handler: Any) -> web.StreamResponse:
            request["app"] = app_claim
            request["is_dashboard_user"] = app_claim == ""
            request["user"] = user
            return await handler(request)

        middlewares.append(_as_dashboard_user)
    app = web.Application(middlewares=middlewares)
    if user is not None:
        app["state"] = SimpleNamespace(owner_id=_OWNER)
    app.router.add_get("/api/themes", th.api_themes)
    app.router.add_post("/api/themes/install", th.api_themes_install)
    app.router.add_get("/api/themes/{slug}", th.api_theme_detail)
    app.router.add_put("/api/themes/{slug}", th.api_theme_detail)
    app.router.add_delete("/api/themes/{slug}", th.api_theme_detail)
    app.router.add_post("/api/themes/{slug}/refresh", th.api_themes_refresh)
    async with TestClient(TestServer(app, host="127.0.0.1", port=0)) as client:
        kwargs: dict[str, Any] = {}
        if raw is not None:
            kwargs["data"] = raw
            kwargs["headers"] = {"Content-Type": "application/json"}
        elif body is not None:
            kwargs["json"] = body
        if headers:
            kwargs["headers"] = {**kwargs.get("headers", {}), **headers}
        resp = await client.request(method, path, **kwargs)
        return resp.status, await resp.json()


async def _install(source: dict[str, str]) -> dict:
    status, body = await _call("POST", "/api/themes/install", body={"source": source})
    assert status == 200, body
    return body


async def _refresh(slug: str = "lcars", **kw: Any) -> tuple[int, dict]:
    """Refresh as the owner's dashboard session unless ``user`` says otherwise: the
    owner is the caller who sees the recorded source in the response."""
    kw.setdefault("user", _OWNER)
    return await _call("POST", f"/api/themes/{slug}/refresh", **kw)


def _installed_row(rows: list[dict], slug: str = "lcars") -> dict:
    (row,) = [r for r in rows if r["slug"] == slug]
    return row


# ── The record ─────────────────────────────────────────────────────────────


class TestSourceRecord:
    @pytest.mark.asyncio
    async def test_local_install_records_the_resolved_folder(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack")
        body = await _install({"type": "local", "path": str(src)})

        assert "source_recorded" not in body
        assert set(body["theme"]) == {"slug", "name", "emoji", "level", "source"}
        rec = _record(themes_dir)
        assert rec["schema"] == 1 and rec["slug"] == "lcars" and rec["type"] == "local"
        assert os.path.samefile(rec["path"], src)
        assert "url" not in rec and rec["ref"] is None and rec["commit"] is None
        assert len(rec["content_sha256"]) == 64 and rec["installed_at"].endswith("+00:00")
        # Beside the pack, never inside it: the pack still validates and serves.
        assert not any(p.name.startswith(".") for p in (themes_dir / "lcars").iterdir())
        status, detail = await _call("GET", "/api/themes/lcars")
        assert status == 200 and detail["slug"] == "lcars"

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    @pytest.mark.asyncio
    async def test_record_and_its_directory_are_owner_only(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        assert stat.S_IMODE(os.stat(themes_dir / ".sources").st_mode) == 0o700
        assert stat.S_IMODE(os.stat(_record_file(themes_dir)).st_mode) == 0o600

    @pytest.mark.asyncio
    async def test_github_install_records_url_and_commit(
        self, themes_dir: Path, allow_install: None, github_stub: dict[str, Any]
    ) -> None:
        _pack(github_stub["repo"])
        await _install({"type": "github", "url": "https://github.com/o/r"})

        rec = _record(themes_dir)
        assert (rec["type"], rec["url"], rec["commit"]) == (
            "github",
            "https://github.com/o/r",
            _SHA_A,
        )
        assert "path" not in rec

    @pytest.mark.asyncio
    async def test_unresolvable_commit_records_null_and_still_installs(
        self, themes_dir: Path, allow_install: None, github_stub: dict[str, Any]
    ) -> None:
        _pack(github_stub["repo"])
        github_stub["commit"] = None
        await _install({"type": "github", "url": "https://github.com/o/r"})
        assert _record(themes_dir)["commit"] is None

    def test_zip_install_records_no_locator(self, themes_dir: Path, tmp_path: Path) -> None:
        import io
        import zipfile

        buf = io.BytesIO()
        pack = _pack(tmp_path / "zipsrc")
        with zipfile.ZipFile(buf, "w") as zf:
            for f in pack.iterdir():
                zf.write(f, f.name)
        theme, err, _status, _code = th._do_install_zip(buf.getvalue())

        assert err is None and theme is not None
        rec = _record(themes_dir)
        assert rec["type"] == "zip"
        assert "path" not in rec and "url" not in rec
        # The unpacked temp folder appears nowhere in the record.
        assert "theme-zip-" not in _record_file(themes_dir).read_text("utf-8")

    @pytest.mark.asyncio
    async def test_failed_record_write_still_installs_and_says_so(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(theme_sources, "write_record", lambda slug, record: False)
        body = await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        assert body["source_recorded"] is False
        assert (themes_dir / "lcars" / "theme.json").is_file()

    @pytest.mark.asyncio
    async def test_a_failed_write_drops_the_previous_sources_record(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Install from folder A (recorded), then from folder B with the record
        # write failing: the record naming A must not survive, or Refresh would
        # fetch A over B and call it up to date.
        await _install({"type": "local", "path": str(_pack(tmp_path / "a", accent="#aaaaaa"))})
        assert _record_file(themes_dir).is_file()

        real_at, real_write = theme_sources.atomic_write_at, theme_sources.atomic_write

        def _fail_at(fd: int, name: str, *a: Any, **k: Any) -> None:
            if name == "lcars.json":
                raise OSError(28, "No space left on device")
            real_at(fd, name, *a, **k)

        def _fail(path: Path, *a: Any, **k: Any) -> None:
            if Path(path).name == "lcars.json":
                raise OSError(28, "No space left on device")
            real_write(path, *a, **k)

        monkeypatch.setattr(theme_sources, "atomic_write_at", _fail_at)
        monkeypatch.setattr(theme_sources, "atomic_write", _fail)
        body = await _install(
            {"type": "local", "path": str(_pack(tmp_path / "b", accent="#bbbbbb"))}
        )
        assert body["source_recorded"] is False
        assert _accent(themes_dir) == "#bbbbbb"
        assert not _record_file(themes_dir).exists()
        assert not _prior_file(themes_dir).exists()  # A's set-aside record went too

        status, listing = await _call("GET", "/api/themes")
        assert status == 200
        row = _installed_row(listing["themes"])
        assert row["refreshable"] is False and row["install_source"] is None
        status, out = await _refresh()
        assert status == 409 and out["code"] == "theme_source_not_recorded"
        assert _accent(themes_dir) == "#bbbbbb"

    @pytest.mark.asyncio
    async def test_a_record_dir_that_will_not_open_at_write_time_leaves_no_old_record(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The write's own pin of ``.sources/`` fails (``EMFILE``), so it can neither
        write the record nor remove one. The record naming A was already cleared
        before the swap, so Refresh cannot restore A over B."""
        await _install({"type": "local", "path": str(_pack(tmp_path / "a", accent="#aaaaaa"))})
        assert _record_file(themes_dir).is_file()
        real_pin = theme_sources._pin_sources_dir

        def _pin(*, create: bool) -> int | None:
            # Only the record write after the swap: the journal before it is
            # written through the same pin while pack A is still at the slug.
            if create and _accent(themes_dir) == "#bbbbbb":
                return None
            return real_pin(create=create)

        monkeypatch.setattr(theme_sources, "_pin_sources_dir", _pin)
        body = await _install(
            {"type": "local", "path": str(_pack(tmp_path / "b", accent="#bbbbbb"))}
        )
        assert body["source_recorded"] is False and _accent(themes_dir) == "#bbbbbb"
        assert not _record_file(themes_dir).exists()
        status, out = await _refresh()
        assert status == 409 and out["code"] == "theme_source_not_recorded"
        assert _accent(themes_dir) == "#bbbbbb"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("route", "failure"),
        [
            ("install", "no-descriptor"),
            ("install", "unlink-refused"),
            ("refresh", "unlink-refused"),
        ],
    )
    async def test_an_old_record_that_cannot_be_cleared_refuses_and_changes_nothing(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        route: str,
        failure: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A's record cannot be cleared before the swap: no descriptor for the real
        ``.sources/`` that holds it, or its removal refused. The install (or
        refresh) is refused before the swap, so pack A and the record naming A stay
        together. The refusal says the records directory is the cause and the log
        names it, so an owner whose directory keeps failing can find it. (A refresh
        with no descriptor at all never gets this far: its own read of the record
        answers "not recorded".)"""
        src = _pack(tmp_path / "a", accent="#aaaaaa")
        await _install({"type": "local", "path": str(src)})
        before = _record_file(themes_dir).read_bytes()
        if failure == "no-descriptor":
            monkeypatch.setattr(theme_sources, "_pin_sources_dir", lambda *, create: None)
        else:
            # Setting the record aside is a rename (os.replace on POSIX, the retry
            # helper by path on Windows); refuse whichever moves lcars.json.
            real_replace = os.replace
            real_retry = theme_sources.replace_with_retry

            def _refuse(src: Any) -> None:
                if os.fspath(src).endswith("lcars.json"):
                    raise PermissionError(13, "Permission denied")

            def _replace(src: Any, dst: Any, *a: Any, **k: Any) -> None:
                _refuse(src)
                real_replace(src, dst, *a, **k)

            def _retry(src: Any, dst: Any, *a: Any, **k: Any) -> Any:
                _refuse(src)
                return real_retry(src, dst, *a, **k)

            monkeypatch.setattr(os, "replace", _replace)
            monkeypatch.setattr(theme_sources, "replace_with_retry", _retry)
        if route == "install":
            target = _pack(tmp_path / "b", accent="#bbbbbb")
            status, out = await _call(
                "POST",
                "/api/themes/install",
                body={"source": {"type": "local", "path": str(target)}},
            )
        else:
            _pack(src, accent="#cccccc")
            status, out = await _refresh()
        assert status == 503 and out["code"] == "theme_source_record_stuck", out
        assert "theme records directory (themes/.sources)" in out["error"]
        assert str(themes_dir / ".sources") not in out["error"]  # a relative name only
        logged = [r.getMessage() for r in caplog.records if r.name == theme_sources.__name__]
        assert any(str(themes_dir / ".sources") in m for m in logged), logged
        assert _accent(themes_dir) == "#aaaaaa"
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists()
        assert not [p for p in themes_dir.iterdir() if p.name not in {"lcars", ".sources"}]

    def test_clearing_reads_a_missing_linked_or_replaced_records_dir_as_cleared(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        d = themes_dir / ".sources"
        assert theme_sources.stash_record_before_swap("lcars") is True  # no .sources/
        d.write_text("not a directory", encoding="utf-8")
        assert theme_sources.stash_record_before_swap("lcars") is True  # a file
        d.unlink()
        d.mkdir()
        (d / "lcars.json").write_text("{}", encoding="utf-8")
        with monkeypatch.context() as m:
            m.setattr(theme_sources, "_pin_sources_dir", lambda *, create: None)
            # A real directory that would not open may open later with the record
            # still in it, and nothing inside it is probed except through the pin.
            assert theme_sources.stash_record_before_swap("lcars") is False
        assert (d / "lcars.json").is_file() and not (d / "lcars.json.prior").exists()
        assert theme_sources.stash_record_before_swap("lcars") is True
        assert not (d / "lcars.json").exists()
        assert (d / "lcars.json.prior").read_text("utf-8") == "{}"  # set aside, not lost
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "lcars.json").write_text("{}", encoding="utf-8")
        shutil.rmtree(d)
        try:
            os.symlink(elsewhere, d, target_is_directory=True)
        except (OSError, NotImplementedError):
            return  # the link case needs symlinks; the rest ran
        assert theme_sources.stash_record_before_swap("lcars") is True
        # Nothing renamed or removed through the link.
        assert sorted(p.name for p in elsewhere.iterdir()) == ["lcars.json"]

    def test_a_link_in_place_of_the_records_directory_is_never_followed(
        self, themes_dir: Path, tmp_path: Path
    ) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        planted = json.loads(_rec(schema=1, slug="lcars", type="local", path=str(tmp_path)))
        (elsewhere / "lcars.json").write_text(json.dumps(planted), encoding="utf-8")
        try:
            os.symlink(elsewhere, themes_dir / ".sources", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available here")
        # Not written through, not read through, not removed through.
        assert theme_sources.write_record("lcars", {"schema": 1}) is False
        assert theme_sources.read_record("lcars") is None
        theme_sources.remove_record("lcars")
        assert sorted(p.name for p in elsewhere.iterdir()) == ["lcars.json"]
        assert json.loads((elsewhere / "lcars.json").read_text("utf-8")) == planted

    @pytest.mark.asyncio
    async def test_delete_does_not_remove_through_a_linked_records_directory(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        shutil.rmtree(themes_dir / ".sources")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "lcars.json").write_text("{}", encoding="utf-8")
        try:
            os.symlink(elsewhere, themes_dir / ".sources", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available here")
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and not (themes_dir / "lcars").exists()
        assert (elsewhere / "lcars.json").is_file()

    @pytest.mark.parametrize(
        "content",
        [
            "not json",
            _rec(schema=2, slug="lcars", type="local", path="/x"),
            _rec(schema=1, slug="other", type="local", path="/x"),
            _rec(schema=1, slug="lcars", type="ftp"),
            _rec(schema=1, slug="lcars", type="github"),
            _rec(schema=1, slug="lcars", type="local", path=""),
            _rec(schema=1, slug="lcars", type="zip", commit=7),
            *_WRONGLY_TYPED_RECORDS,
            *_BAD_DIGEST_RECORDS,
            *_BAD_COMMIT_RECORDS,
        ],
    )
    def test_malformed_record_reads_as_none(self, themes_dir: Path, content: str) -> None:
        _record_file(themes_dir).parent.mkdir()
        _record_file(themes_dir).write_text(content, encoding="utf-8")
        assert theme_sources.read_record("lcars") is None

    @pytest.mark.parametrize("commit", ["absent", None, _SHA_A, "c" * 64])
    def test_the_base_of_the_malformed_cases_is_itself_a_valid_record(
        self, themes_dir: Path, commit: str | None
    ) -> None:
        """Each malformed case changes one field of this record; it must read, or the
        cases above would pass for the wrong reason. A SHA-1 or SHA-256 commit reads."""
        fields: dict[str, Any] = {} if commit == "absent" else {"commit": commit}
        _record_file(themes_dir).parent.mkdir()
        _record_file(themes_dir).write_text(
            _rec(schema=1, slug="lcars", type="local", path="/x", **fields), encoding="utf-8"
        )
        assert theme_sources.read_record("lcars") is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content", [*_WRONGLY_TYPED_RECORDS, *_BAD_DIGEST_RECORDS, *_BAD_COMMIT_RECORDS]
    )
    async def test_a_wrongly_typed_record_lists_and_refuses_like_no_record(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, content: str
    ) -> None:
        """A hand-edited record whose fields have the wrong JSON type does not fail the
        list (it was a TypeError, a 500, for an unhashable ``type``): the pack lists as
        not refreshable and Refresh answers "not recorded"."""
        shutil.copytree(_pack(tmp_path / "pack"), themes_dir / "lcars")
        _record_file(themes_dir).parent.mkdir()
        _record_file(themes_dir).write_text(content, encoding="utf-8")

        status, body = await _call("GET", "/api/themes")
        assert status == 200, body
        row = _installed_row(body["themes"])
        assert row["refreshable"] is False and row["install_source"] is None
        status, body = await _refresh()
        assert status == 409 and body["code"] == "theme_source_not_recorded"

    @pytest.mark.asyncio
    async def test_delete_removes_the_record(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200
        assert not (themes_dir / "lcars").exists()
        assert not _record_file(themes_dir).exists()


# ── The list ───────────────────────────────────────────────────────────────


class TestListedSource:
    @pytest.mark.asyncio
    async def test_rows_say_whether_and_from_where_a_pack_refreshes(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, owner_subject: str
    ) -> None:
        src = _pack(tmp_path / "pack")
        await _install({"type": "local", "path": str(src)})
        # Installed before sources were recorded: a pack dir with no record.
        shutil.copytree(_pack(tmp_path / "legacy", slug="old", name="Old"), themes_dir / "old")
        _pack(tmp_path / "zipped", slug="zipped", name="Zipped")
        th._do_install("local", {"path": str(tmp_path / "zipped")}, record_type="zip")

        status, body = await _call("GET", "/api/themes", user=owner_subject)
        assert status == 200
        rows = body["themes"]
        local = _installed_row(rows)
        assert local["refreshable"] is True and local["source"] == "installed"
        assert local["install_source"]["type"] == "local"
        assert os.path.samefile(local["install_source"]["path"], src)
        assert _installed_row(rows, "old")["refreshable"] is False
        assert _installed_row(rows, "old")["install_source"] is None
        assert _installed_row(rows, "zipped")["refreshable"] is False
        assert _installed_row(rows, "zipped")["install_source"] == {"type": "zip"}
        assert not any(r["slug"].startswith(".") for r in rows)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("caller", "relayed"),
        [("U0SOMEONEELSE", False), (None, False), (_OWNER, True)],
        ids=["other-session", "no-state", "owner-through-pane-relay"],
    )
    async def test_only_the_owner_sees_where_a_pack_came_from(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        github_stub: dict[str, Any],
        owner_subject: str,
        caller: str | None,
        relayed: bool,
    ) -> None:
        """A dashboard session the theme write gate refuses (an allowlist link), a
        request with no dashboard state to judge, and the owner's session reached
        through the pane relay (a capability holder's view) see that a pack
        refreshes and its source type, never the recorded URL or local path."""
        from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

        src = _pack(tmp_path / "pack")
        await _install({"type": "local", "path": str(src)})
        github_stub["repo"] = _pack(tmp_path / "upstream", slug="gh", name="GH")
        await _install({"type": "github", "url": "https://github.com/acme/gh-theme"})

        status, body = await _call(
            "GET",
            "/api/themes",
            user=caller,
            headers={PANE_RELAY_MARKER: "1"} if relayed else None,
        )
        assert status == 200
        rows = body["themes"]
        local, gh = _installed_row(rows), _installed_row(rows, "gh")
        assert local["refreshable"] is True and local["install_source"] == {"type": "local"}
        assert gh["refreshable"] is True and gh["install_source"] == {"type": "github"}
        assert str(src) not in json.dumps(body) and "acme" not in json.dumps(body)
        # The owner, on the same packs, still sees both locators.
        _, owner_body = await _call("GET", "/api/themes", user=owner_subject)
        assert os.path.samefile(_installed_row(owner_body["themes"])["install_source"]["path"], src)
        assert _installed_row(owner_body["themes"], "gh")["install_source"]["url"] == (
            "https://github.com/acme/gh-theme"
        )


def _hidden_caller(kind: str) -> dict[str, Any]:
    """``_call`` keywords for a caller the theme list hides the recorded source from."""
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    if kind == "owner-through-pane-relay":
        return {"user": _OWNER, "headers": {PANE_RELAY_MARKER: "1"}}
    if kind == "app-token":
        return {"user": _OWNER, "app_claim": "some-app"}
    return {"user": None}  # an internal caller: no dashboard identity at all


def _json_text(value: str) -> str:
    """*value* as it appears inside a JSON body (backslashes escaped on Windows)."""
    return json.dumps(value)[1:-1]


class TestRefreshHidesTheSourceFromWhomTheListHidesIt:
    """The refresh response follows the list's rule: a caller that sees only the
    source type in ``GET /api/themes`` gets no recorded path or URL from refresh
    either, neither in the ``refresh`` block nor in a refusal's message."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["owner-through-pane-relay", "app-token", "internal-caller"])
    async def test_a_local_refresh_and_its_moved_folder_refusal_name_no_path(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, kind: str
    ) -> None:
        src = _pack(tmp_path / "pack", accent="#111111")
        await _install({"type": "local", "path": str(src)})
        recorded = _record(themes_dir)["path"]
        _pack(src, accent="#222222")

        status, body = await _refresh(**_hidden_caller(kind))
        assert status == 200, body
        assert set(body["refresh"]) == {"type", "previous_commit", "commit", "changed"}
        assert body["refresh"]["type"] == "local" and body["refresh"]["changed"] is True
        assert _json_text(recorded) not in json.dumps(body)
        assert _accent(themes_dir) == "#222222"

        # The recorded folder is gone: the install's refusal quotes the path.
        shutil.move(str(src), str(tmp_path / "moved"))
        owner_status, owner_body = await _refresh()
        assert owner_status == 400 and recorded in owner_body["error"]
        status, body = await _refresh(**_hidden_caller(kind))
        assert (status, body["code"]) == (owner_status, owner_body["code"])
        assert body["error"] == th._THEME_REFRESH_SOURCE_REFUSED
        assert _json_text(recorded) not in json.dumps(body)
        assert _accent(themes_dir) == "#222222"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["owner-through-pane-relay", "app-token", "internal-caller"])
    async def test_a_github_refresh_names_no_url(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        github_stub: dict[str, Any],
        kind: str,
    ) -> None:
        url = "https://github.com/acme/gh-theme"
        github_stub["repo"] = _pack(tmp_path / "upstream")
        await _install({"type": "github", "url": url})
        github_stub["commit"] = _SHA_B

        status, body = await _refresh(**_hidden_caller(kind))
        assert status == 200, body
        assert body["refresh"] == {
            "type": "github",
            "previous_commit": _SHA_A,
            "commit": _SHA_B,
            "changed": True,
        }
        assert "acme" not in json.dumps(body)
        owner_status, owner_body = await _refresh()
        assert owner_status == 200 and owner_body["refresh"]["url"] == url

    @pytest.mark.asyncio
    async def test_a_fixed_refusal_keeps_its_message_for_every_caller(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, github_stub: dict[str, Any]
    ) -> None:
        """Only an install refusal that can quote the source is replaced: this
        module's fixed messages (here the renamed-upstream one) name no locator."""
        github_stub["repo"] = _pack(tmp_path / "upstream")
        await _install({"type": "github", "url": "https://github.com/acme/gh-theme"})
        github_stub["repo"] = _pack(tmp_path / "renamed", slug="other", name="Other")
        status, body = await _refresh(**_hidden_caller("owner-through-pane-relay"))
        assert (status, body["code"]) == (409, "theme_refresh_slug_changed")
        assert body["error"] == th._THEME_REFRESH_SLUG_CHANGED


class TestOfficialPacks:
    """Packs that ship with Kiro Crew (``theme_validate._OFFICIAL_THEME_SLUGS``) have no
    record: they list as not refreshable, and refresh never reaches into the shipped
    directory. A pack the person installs under an official slug is theirs, and it
    records and refreshes like any other."""

    @pytest.mark.asyncio
    async def test_an_official_row_carries_the_same_fields_and_is_not_refreshable(
        self, themes_dir: Path
    ) -> None:
        from kiro_crew.dashboard import theme_validate as tv

        assert tv._OFFICIAL_THEME_SLUGS, "no official pack ships; this test has nothing to list"
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200
        rows = [r for r in body["themes"] if r.get("official")]
        assert [r["slug"] for r in rows] == list(tv._OFFICIAL_THEME_SLUGS)
        for row in rows:
            assert row["source"] == "installed"
            assert row["refreshable"] is False and row["install_source"] is None

    @pytest.mark.asyncio
    async def test_refreshing_an_official_pack_is_404_and_writes_nothing(
        self, themes_dir: Path, allow_install: None
    ) -> None:
        from kiro_crew.dashboard import theme_validate as tv

        slug = tv._OFFICIAL_THEME_SLUGS[0]
        shipped = tv._OFFICIAL_THEMES_DIR / slug
        before = sorted(
            (p.relative_to(shipped).as_posix(), p.stat().st_mtime_ns) for p in shipped.rglob("*")
        )
        status, body = await _refresh(slug)
        assert (status, body["code"]) == (404, "theme_not_found")
        assert not (themes_dir / ".sources").exists() and not (themes_dir / slug).exists()
        after = sorted(
            (p.relative_to(shipped).as_posix(), p.stat().st_mtime_ns) for p in shipped.rglob("*")
        )
        assert after == before

    @pytest.mark.asyncio
    async def test_the_persons_own_pack_under_an_official_slug_records_and_refreshes(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        from kiro_crew.dashboard import theme_validate as tv

        slug = tv._OFFICIAL_THEME_SLUGS[0]
        src = _pack(tmp_path / "mine", slug=slug, name="Mine", accent="#123456")
        body = await _install({"type": "local", "path": str(src)})
        assert body["slug"] == slug and _record(themes_dir, slug)["type"] == "local"
        status, listing = await _call("GET", "/api/themes", user=_OWNER)
        (row,) = [r for r in listing["themes"] if r["slug"] == slug]
        assert row.get("official") is None and row["refreshable"] is True
        _pack(src, slug=slug, name="Mine", accent="#654321")
        status, out = await _refresh(slug)
        assert status == 200 and out["refresh"]["changed"] is True
        assert _accent(themes_dir, slug) == "#654321"


# JSON nested past the decoder's limit, inside the 16 KiB record and manifest caps.
_TOO_DEEP = "[" * 16384


class TestFailedSwapsDeepJsonAndRecordFiles:
    """A swap that fails keeps the old record; a read never adds an owner bit to
    ``.sources/``; a Windows record is written owner-only; JSON nested too deep reads
    as malformed; and two same-second installs of the same bytes are told apart."""

    @pytest.mark.parametrize("failure", ["rename-raises", "swap-refused"])
    def test_a_swap_that_fails_leaves_the_old_pack_with_its_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        a = _pack(tmp_path / "a", accent="#aaaaaa")
        assert th._do_install("local", {"path": str(a)})[2] == 200
        before = _record_file(themes_dir).read_bytes()
        dest = themes_dir / "lcars"
        if failure == "rename-raises":
            real_replace = Path.replace

            def _replace(self: Path, target: Any) -> Path:
                if self == dest:  # a Windows sharing violation on the old pack
                    raise PermissionError(13, "The process cannot access the file")
                return real_replace(self, target)

            monkeypatch.setattr(Path, "replace", _replace)
            with pytest.raises(PermissionError):
                th._do_install("local", {"path": str(_pack(tmp_path / "b", accent="#bbbbbb"))})
        else:
            monkeypatch.setattr(th, "_tree_contains_directory", lambda root, st: True)
            _, err, status = th._do_install(
                "local", {"path": str(_pack(tmp_path / "b", accent="#bbbbbb"))}
            )
            assert status == 400 and "moved into the install destination" in (err or "")
        assert _accent(themes_dir) == "#aaaaaa"
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists()

    def test_a_failure_after_the_new_pack_landed_leaves_it_unrecorded(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The new pack is at the slug and only the clean-up of the displaced old pack
        fails, with an exception that is not an ``OSError``. The old record must not be
        put back: it names the source the new pack replaced."""

        class _Injected(BaseException):
            pass

        a = _pack(tmp_path / "a", accent="#aaaaaa")
        assert th._do_install("local", {"path": str(a)})[2] == 200
        assert _record(themes_dir)["path"] == str(a.resolve())
        real_rmtree = shutil.rmtree

        def _rmtree(path: Any, *args: Any, **kw: Any) -> None:
            if Path(path).name.startswith(".lcars.old-"):
                raise _Injected("clean-up of the displaced pack failed")
            real_rmtree(path, *args, **kw)

        b = _pack(tmp_path / "b", accent="#bbbbbb")
        with monkeypatch.context() as m, pytest.raises(_Injected):
            m.setattr(shutil, "rmtree", _rmtree)
            th._do_install("local", {"path": str(b)})
        assert _accent(themes_dir) == "#bbbbbb"
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        assert theme_sources.read_record("lcars") is None

    @pytest.mark.asyncio
    async def test_editing_a_theme_whose_file_is_nested_too_deep_rewrites_it(
        self, themes_dir: Path
    ) -> None:
        """The edit route reads the existing file only to keep its ``created_at``; a
        file nested past the decoder's limit is treated like an unreadable one."""
        (themes_dir / "deep.json").write_text(_TOO_DEEP, encoding="utf-8")
        body = {"name": "Deep", "emoji": "🌊", **_VALID_VARS}
        status, out = await _call("PUT", "/api/themes/deep", body=body, user=_OWNER)
        assert status == 200 and out["theme"]["name"] == "Deep", out
        saved = json.loads((themes_dir / "deep.json").read_text("utf-8"))
        assert saved["slug"] == "deep" and saved["created_at"]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("start", "after"), [(0o500, 0o500), (0o755, 0o700), (0o700, 0o700)])
    async def test_reading_records_takes_group_and_other_bits_and_adds_none(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, start: int, after: int
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        d = themes_dir / ".sources"
        os.chmod(d, start)
        try:
            assert theme_sources.read_record("lcars") is not None
            status, body = await _call("GET", "/api/themes", user=_OWNER)
            assert status == 200 and _installed_row(body["themes"])["refreshable"] is True
            assert stat.S_IMODE(os.stat(d).st_mode) == after
        finally:
            os.chmod(d, stat.S_IRWXU)  # back to owner-only so tmp_path cleans up

    def test_a_windows_record_is_written_owner_only(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def _atomic_write(path: Path, content: str | bytes, **kw: Any) -> None:
            calls.append({**kw, "bytes": isinstance(content, bytes)})
            data = content if isinstance(content, bytes) else content.encode("utf-8")
            Path(path).write_bytes(data)

        monkeypatch.setattr(theme_sources, "IS_POSIX", False)
        monkeypatch.setattr(theme_sources, "atomic_write", _atomic_write)
        record = theme_sources.build_record(
            "lcars", "local", path="/x", commit=None, content_sha256="0" * 64, installed_at="t"
        )
        assert theme_sources.write_record("lcars", record) is True
        assert calls and all(kw.get("restrict_to_owner") is True for kw in calls), calls
        # The write hands over bytes, so no newline translation can apply.
        assert [c["bytes"] for c in calls] == [True]
        before = _record_file(themes_dir).read_bytes()
        # Setting the record aside and putting it back are renames by path through
        # the sharing-violation retry: the very file, with its owner-only DACL, and
        # never a second write.
        renames: list[tuple[str, str]] = []
        real_retry = theme_sources.replace_with_retry

        def _retry(src: Any, dst: Any, *a: Any, **k: Any) -> Any:
            renames.append((Path(src).name, Path(dst).name))
            return real_retry(src, dst, *a, **k)

        monkeypatch.setattr(theme_sources, "replace_with_retry", _retry)
        assert theme_sources.stash_record_before_swap("lcars") is True
        assert not _record_file(themes_dir).exists() and _prior_file(themes_dir).is_file()
        assert theme_sources.restore_stashed_record("lcars") is True
        assert renames == [("lcars.json", "lcars.json.prior"), ("lcars.json.prior", "lcars.json")]
        assert len(calls) == 1
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists()

    def test_a_restored_record_is_byte_identical_under_windows_text_newlines(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``atomic_write`` writes text with ``newline=None``, which on Windows turns
        every ``\\n`` into ``\\r\\n``; bytes pass through. This replays that rule on
        any platform: a record restored through text would come back ``\\r\\r\\n``."""

        def _windows_atomic_write(path: Path, content: str | bytes, **kw: Any) -> None:
            if isinstance(content, str):
                content = content.replace("\n", "\r\n").encode("utf-8")
            Path(path).write_bytes(content)

        monkeypatch.setattr(theme_sources, "IS_POSIX", False)
        monkeypatch.setattr(theme_sources, "atomic_write", _windows_atomic_write)
        record = theme_sources.build_record(
            "lcars", "local", path="/x", commit=None, content_sha256="0" * 64, installed_at="t"
        )
        assert theme_sources.write_record("lcars", record) is True
        before = _record_file(themes_dir).read_bytes()
        assert b"\r" not in before  # the same bytes on every platform
        assert theme_sources.stash_record_before_swap("lcars") is True
        assert not _record_file(themes_dir).exists()
        assert theme_sources.restore_stashed_record("lcars") is True
        assert _record_file(themes_dir).read_bytes() == before
        # A record an older build wrote with CRLF comes back exactly as it was too.
        crlf = before.replace(b"\n", b"\r\n")
        _record_file(themes_dir).write_bytes(crlf)
        assert theme_sources.stash_record_before_swap("lcars") is True
        assert theme_sources.restore_stashed_record("lcars") is True
        assert _record_file(themes_dir).read_bytes() == crlf

    @pytest.mark.asyncio
    async def test_a_record_nested_too_deep_reads_as_none_and_the_list_still_loads(
        self, themes_dir: Path, tmp_path: Path
    ) -> None:
        shutil.copytree(_pack(tmp_path / "pack"), themes_dir / "lcars")
        _record_file(themes_dir).parent.mkdir()
        _record_file(themes_dir).write_text(_TOO_DEEP, encoding="utf-8")
        assert theme_sources.read_record("lcars") is None
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200, body
        assert _installed_row(body["themes"])["refreshable"] is False

    @pytest.mark.asyncio
    async def test_theme_files_nested_too_deep_do_not_fail_their_routes(
        self, themes_dir: Path, tmp_path: Path
    ) -> None:
        """The same class of input in the theme files beside the records: an editor
        theme's ``.json`` and an installed pack's ``theme.json``."""
        (themes_dir / "deep.json").write_text(_TOO_DEEP, encoding="utf-8")
        shutil.copytree(_pack(tmp_path / "pack"), themes_dir / "lcars")
        (themes_dir / "odd").mkdir()
        (themes_dir / "odd" / "theme.json").write_text(_TOO_DEEP, encoding="utf-8")
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200, body
        slugs = {r["slug"] for r in body["themes"]}
        assert "lcars" in slugs and "deep" not in slugs and "odd" not in slugs
        status, body = await _call("GET", "/api/themes/deep")
        assert (status, body) == (500, {"error": "failed to read theme"})
        assert th._installed_theme_identity("odd") is None

    def test_two_same_second_installs_of_the_same_bytes_are_told_apart(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A refresh that read the record before another install of the same source
        and bytes, within one second, must still see that install and refuse."""
        from datetime import datetime as real_datetime

        class _Frozen(real_datetime):
            @classmethod
            def now(cls, tz: Any = None) -> "_Frozen":
                return cls(2026, 12, 24, 12, 0, 0, tzinfo=tz)

        monkeypatch.setattr(th, "datetime", _Frozen)
        src = _pack(tmp_path / "pack")
        assert th._do_install("local", {"path": str(src)})[2] == 200
        previous = theme_sources.read_record("lcars")
        assert th._do_install("local", {"path": str(src)})[2] == 200
        current = theme_sources.read_record("lcars")
        assert previous is not None and current is not None
        same_but_generation = {k: v for k, v in previous.items() if k != "generation"}
        assert same_but_generation == {k: v for k, v in current.items() if k != "generation"}
        _, err, status = th._do_install(
            "local", {"path": previous["path"]}, expected_slug="lcars", expected_record=previous
        )
        assert (err, status) == (th._THEME_REFRESH_CONFLICT, 409)


# ── A crash in the middle of a promotion ───────────────────────────────────


class _Crash(BaseException):
    """The process stops here: nothing after it runs. From the crash on, every
    clean-up the product would run on the way out (restoring or removing the
    set-aside record, removing the journal, recovery) is a no-op."""


def _journal_file(themes_dir: Path, slug: str = "lcars") -> Path:
    return themes_dir / ".sources" / f"{slug}.json.swap"


def _ident(path: Path) -> list[int]:
    info = os.stat(path, follow_symlinks=False)
    return [info.st_dev, info.st_ino]


def _backups(themes_dir: Path, slug: str = "lcars") -> list[str]:
    return sorted(p.name for p in themes_dir.iterdir() if p.name.startswith(f".{slug}.old-"))


#: Every step of a promotion a process can stop after (or, for ``journal-before``
#: and ``rmtree-old``, at), in order, and what recovery must make of it: the
#: record of folder ``a`` put back onto the original directory, the record of
#: folder ``b`` kept, or no record at all (never ``a``'s record on ``b``'s pack).
_CRASH_POINTS = {
    "journal-before": "a",
    "journal-after": "a",
    "stash-after": "a",
    "rename1-after": "a",
    "rename2-after": None,
    "discard-after": None,
    "rmtree-old": None,
    "record-after": "b",
    "backstop-after": "b",
    "journal-removed-after": "b",
    "rollback-after": "a",
}


def _crash_at(
    themes_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    *,
    b_accent: str = "#bbbbbb",
    discards_fail: bool = False,
) -> bytes:
    """Install from folder ``a`` (recorded), then stop the install from folder ``b`` at
    *point*. Returns ``a``'s record bytes. ``b_accent="#aaaaaa"`` gives ``b`` exactly
    ``a``'s bytes. ``rollback-after`` refuses the swap and stops right after the old
    pack is renamed back. *discards_fail* makes both removals of the set-aside
    record do nothing, as when they fail."""
    a = _pack(tmp_path / "a", accent="#aaaaaa")
    assert th._do_install("local", {"path": str(a)})[2] == 200
    before = _record_file(themes_dir).read_bytes()
    b = _pack(tmp_path / "b", accent=b_accent)
    dest = themes_dir / "lcars"
    crashed = [False]
    discards = [0]
    real = {
        name: getattr(theme_sources, name)
        for name in (
            "write_swap_journal",
            "stash_record_before_swap",
            "discard_stashed_record",
            "write_record",
            "remove_swap_journal",
            "settle_stashed_record",
        )
    }
    real_recover = th._recover_stashed_record_locked
    real_replace, real_rename, real_rmtree = Path.replace, Path.rename, shutil.rmtree

    def _crash() -> None:
        crashed[0] = True
        raise _Crash

    def _after(name: str, label: str):  # noqa: ANN202
        def _wrapped(*args: Any, **kw: Any) -> Any:
            if crashed[0] and name in (
                "discard_stashed_record",
                "remove_swap_journal",
                "settle_stashed_record",
            ):
                return None
            if point == "journal-before" and name == "write_swap_journal":
                _crash()
            if name == "discard_stashed_record":
                discards[0] += 1
                if discards_fail:
                    return None
            out = real[name](*args, **kw)
            if point == label:
                _crash()
            return out

        return _wrapped

    def _replace(self: Path, target: Any) -> Path:
        out = real_replace(self, target)
        if point == "rename1-after" and self == dest:
            _crash()
        if point == "rename2-after" and self.name.startswith(".install-staging-"):
            _crash()
        return out

    def _rename(self: Path, target: Any) -> Path:
        out = real_rename(self, target)
        if point == "rollback-after" and self.name.startswith(".lcars.old-") and not crashed[0]:
            _crash()
        return out

    def _rmtree(path: Any, *args: Any, **kw: Any) -> None:
        if point == "rmtree-old" and Path(path).name.startswith(".lcars.old-"):
            _crash()
        real_rmtree(path, *args, **kw)

    def _recover(slug: str) -> str:
        return "none" if crashed[0] else real_recover(slug)

    with monkeypatch.context() as m:
        m.setattr(
            theme_sources, "write_swap_journal", _after("write_swap_journal", "journal-after")
        )
        m.setattr(
            theme_sources,
            "stash_record_before_swap",
            _after("stash_record_before_swap", "stash-after"),
        )
        discard = _after("discard_stashed_record", "")

        def _discard(slug: str) -> None:
            discard(slug)
            if not crashed[0] and point == "discard-after" and discards[0] == 1:
                _crash()
            if not crashed[0] and point == "backstop-after" and discards[0] == 2:
                _crash()

        m.setattr(theme_sources, "discard_stashed_record", _discard)
        m.setattr(theme_sources, "write_record", _after("write_record", "record-after"))
        m.setattr(
            theme_sources,
            "remove_swap_journal",
            _after("remove_swap_journal", "journal-removed-after"),
        )
        m.setattr(theme_sources, "settle_stashed_record", _after("settle_stashed_record", ""))
        m.setattr(th, "_recover_stashed_record_locked", _recover)
        m.setattr(Path, "replace", _replace)
        m.setattr(Path, "rename", _rename)
        m.setattr(shutil, "rmtree", _rmtree)
        if point == "rollback-after":
            m.setattr(th, "_tree_contains_directory", lambda root, st: True)
        with pytest.raises(_Crash):
            th._do_install("local", {"path": str(b)})
    assert crashed[0], point
    return before


class TestCrashMidPromotion:
    """A promotion writes a journal (the backup name and the old pack directory's
    identity) and sets the old record aside, both on disk, before it swaps
    directories. Whatever step a process stops after, the next list, read, refresh
    or install puts the old record back only onto that very directory (renaming it
    back from the backup first when the slug is empty), never onto another one,
    however alike its bytes, and leaves no set-aside record, journal or backup."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("entry", ["list", "read"])
    @pytest.mark.parametrize("b_accent", ["#bbbbbb", "#aaaaaa"])
    @pytest.mark.parametrize("point", sorted(_CRASH_POINTS))
    async def test_every_crash_point_recovers_to_a_true_record(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        point: str,
        b_accent: str,
        entry: str,
    ) -> None:
        before = _crash_at(themes_dir, tmp_path, monkeypatch, point, b_accent=b_accent)
        if entry == "list":
            status, body = await _call("GET", "/api/themes", user=_OWNER)
            assert status == 200
            row = _installed_row(body["themes"])
            refreshable = row["refreshable"]
        else:
            refreshable = th._read_record_recovering("lcars") is not None
        expected = _CRASH_POINTS[point]
        assert (themes_dir / "lcars").is_dir(), point
        if expected == "a":
            assert refreshable is True
            assert _record_file(themes_dir).read_bytes() == before
            assert _accent(themes_dir) == "#aaaaaa"
        elif expected == "b":
            assert refreshable is True
            assert _record(themes_dir)["path"] == str((tmp_path / "b").resolve())
            assert _accent(themes_dir) == b_accent
        else:
            # B's pack is at the slug, with no record: never A's, even when B holds
            # A's exact bytes from another folder.
            assert refreshable is False
            assert not _record_file(themes_dir).exists()
            assert _accent(themes_dir) == b_accent
        assert not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists()
        assert _backups(themes_dir) == []

    @pytest.mark.asyncio
    async def test_a_crash_between_the_renames_puts_the_pack_back_for_refresh(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stopped after the old pack was moved to its backup and before the new one
        landed: nothing is at the slug, and the list skips dot-named directories.
        Refresh recovers first, so it finds the pack again rather than answering 404."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        assert not (themes_dir / "lcars").exists() and len(_backups(themes_dir)) == 1
        _pack(tmp_path / "a", accent="#cccccc")
        status, out = await _refresh()
        assert status == 200 and out["refresh"]["changed"] is True, out
        assert _accent(themes_dir) == "#cccccc"
        assert _record(themes_dir)["path"] == json.loads(before)["path"]
        assert _backups(themes_dir) == [] and not _journal_file(themes_dir).exists()

    def test_the_backup_comes_back_with_the_identity_it_left_with(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        (backup,) = _backups(themes_dir)
        journal = json.loads(_journal_file(themes_dir).read_text("utf-8"))
        assert journal["backup"] == backup
        assert journal["identity"][:2] == _ident(themes_dir / backup)
        assert th._read_record_recovering("lcars") is not None
        assert _ident(themes_dir / "lcars") == journal["identity"][:2]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["copied", "linked"])
    async def test_the_record_never_goes_onto_another_directory(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        how: str,
    ) -> None:
        """Stopped before the swap, then the directory at the slug is replaced by one
        with the same bytes (a copy), or by a link to the original: neither is the
        journal's directory, so the record is removed, not restored."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        pack = themes_dir / "lcars"
        moved = tmp_path / "moved-pack"
        shutil.copytree(pack, moved)
        shutil.rmtree(pack)
        if how == "copied":
            shutil.copytree(moved, pack)
        else:
            try:
                os.symlink(moved, pack, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("symlinks are not available here")
        assert th._read_record_recovering("lcars") is None
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists()

    def test_a_reused_inode_number_is_not_the_original_directory(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A directory made after the original was deleted can get its freed inode
        number. Where the filesystem keeps a creation time, the journal holds it too,
        and a directory with the same device and inode but another creation time is
        another directory: the record is removed, not restored."""
        probe = tmp_path / "birth-probe"
        probe.mkdir()
        if th.birth_time(os.stat(probe, follow_symlinks=False), path=str(probe)) is None:
            pytest.skip("this filesystem keeps no directory creation time")
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        real_birth = th.birth_time
        monkeypatch.setattr(
            th, "birth_time", lambda info, **kw: (real_birth(info, **kw) or 0.0) + 1.0
        )
        assert th._read_record_recovering("lcars") is None
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()

    def test_an_edit_inside_the_original_directory_keeps_its_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The record names where the directory came from; a file edited inside that
        very directory does not change it, and recovery reads no pack file."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        _pack(themes_dir / "lcars", accent="#eeeeee")
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_an_unreadable_pack_file_does_not_cost_the_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Recovery proves the directory by its identity and reads no file in it, so a
        pack file that cannot be read just then changes nothing."""
        if os.geteuid() == 0:
            pytest.skip("root reads a file whatever its mode")
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        variables = themes_dir / "lcars" / "variables.json"
        os.chmod(variables, 0)
        try:
            assert th._read_record_recovering("lcars") is not None
        finally:
            os.chmod(variables, stat.S_IRUSR | stat.S_IWUSR)
        assert _record_file(themes_dir).read_bytes() == before

    @pytest.mark.parametrize("what", ["pack-dir", "journal", "set-aside-record", "backup"])
    def test_an_inconclusive_check_keeps_every_file_for_a_later_read(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
    ) -> None:
        """A check that fails for a reason other than absence proves nothing: the
        set-aside record and the journal stay, and a later read finishes the job."""
        point = "rename1-after" if what == "backup" else "stash-after"
        before = _crash_at(themes_dir, tmp_path, monkeypatch, point)
        prior, journal = (
            _prior_file(themes_dir).read_bytes(),
            _journal_file(themes_dir).read_bytes(),
        )
        with monkeypatch.context() as m:
            if what in ("pack-dir", "backup"):
                real_identity = th._dir_identity
                target = "lcars" if what == "pack-dir" else ".lcars.old-"

                def _identity(path: Path) -> tuple[str, list[int] | None]:
                    return ("error", None) if path.name.startswith(target) else real_identity(path)

                m.setattr(th, "_dir_identity", _identity)
            else:
                real_read = theme_sources._read_leaf_checked
                real_state = theme_sources._entry_state
                suffix = ".json.swap" if what == "journal" else ".json.prior"

                def _read(fd: int, name: str) -> tuple[str, bytes | None]:
                    return ("error", None) if name.endswith(suffix) else real_read(fd, name)

                def _state(fd: int, name: str) -> str:
                    return "error" if name.endswith(suffix) else real_state(fd, name)

                m.setattr(theme_sources, "_read_leaf_checked", _read)
                m.setattr(theme_sources, "_entry_state", _state)
            assert th._read_record_recovering("lcars") is None
            assert _prior_file(themes_dir).read_bytes() == prior
            assert _journal_file(themes_dir).read_bytes() == journal
            # An install meanwhile is refused rather than overwriting them.
            c = _pack(tmp_path / "c", accent="#dddddd")
            _, err, status = th._do_install("local", {"path": str(c)})
            assert status == 503 and err == th._THEME_SOURCE_RECORD_STUCK
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()

    def test_a_read_while_a_promotion_holds_the_lock_leaves_the_files_to_it(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The list and refresh read without the per-slug lock. Files seen while a
        promotion holds the lock are that promotion's own, so the read answers from
        the live record without waiting and without touching them."""
        before = _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        with th._theme_install_lock("lcars"):
            assert th._read_record_recovering("lcars") is None
            assert _prior_file(themes_dir).read_bytes() == before
            assert _journal_file(themes_dir).exists()
        assert th._read_record_recovering("lcars") is not None
        assert _record_file(themes_dir).read_bytes() == before

    @pytest.mark.parametrize("point", ["stash-after", "rename1-after"])
    def test_with_no_directory_identity_the_pack_stays_unrecorded(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
    ) -> None:
        """A filesystem that reports no identity (``st_ino == 0``) leaves the journal
        with none: nothing proves the directory, so the record is removed (never put on
        a pack it might not describe), while the backup still comes back by its name."""
        real_identity = th._dir_identity

        def _no_ino(path: Path) -> tuple[str, list[int] | None]:
            state, _ = real_identity(path)
            return state, None

        monkeypatch.setattr(th, "_dir_identity", _no_ino)
        _crash_at(themes_dir, tmp_path, monkeypatch, point)
        assert json.loads(_journal_file(themes_dir).read_text("utf-8"))["identity"] is None
        assert th._read_record_recovering("lcars") is None
        assert (themes_dir / "lcars").is_dir() and _accent(themes_dir) == "#aaaaaa"
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists() and _backups(themes_dir) == []

    @pytest.mark.parametrize(
        "journal",
        [
            "not json",
            json.dumps({"schema": 1, "slug": "lcars", "backup": "lcars-other", "identity": None}),
            json.dumps({"schema": 1, "slug": "lcars", "backup": "../elsewhere", "identity": None}),
            json.dumps(
                {
                    "schema": 1,
                    "slug": "lcars",
                    "backup": ".other.old-0123456789ab",
                    "identity": None,
                }
            ),
            json.dumps(
                {"schema": 1, "slug": "lcars", "backup": ".lcars.old-XYZ", "identity": None}
            ),
            json.dumps(
                {
                    "schema": 2,
                    "slug": "lcars",
                    "backup": ".lcars.old-0123456789ab",
                    "identity": None,
                }
            ),
            json.dumps(
                {"schema": 1, "slug": "lcars", "backup": ".lcars.old-0123456789ab", "identity": [1]}
            ),
            "link",
        ],
    )
    def test_a_journal_this_code_did_not_write_moves_no_directory(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal: str
    ) -> None:
        """Recovery renames and removes only a backup a well-formed journal names, and
        only by the swap's own ``.<slug>.old-<12 hex>`` name. Any other journal proves
        nothing: no directory moves, the record is removed, so is the journal."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "rename1-after")
        (backup,) = _backups(themes_dir)
        decoy = themes_dir / "lcars-other"
        decoy.mkdir()
        if journal == "link":
            target = tmp_path / "journal-target.json"
            target.write_bytes(_journal_file(themes_dir).read_bytes())
            _journal_file(themes_dir).unlink()
            try:
                os.symlink(target, _journal_file(themes_dir))
            except (OSError, NotImplementedError):
                pytest.skip("symlinks are not available here")
        else:
            _journal_file(themes_dir).write_text(journal, encoding="utf-8")
        assert th._read_record_recovering("lcars") is None
        assert not (themes_dir / "lcars").exists() and _backups(themes_dir) == [backup]
        assert decoy.is_dir() and not (tmp_path / "elsewhere").exists()
        assert not _prior_file(themes_dir).exists()
        assert not os.path.lexists(_journal_file(themes_dir))

    def test_a_set_aside_record_with_no_journal_is_not_restored(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every promotion that sets a record aside over an existing pack writes the
        journal first, so a set-aside record without one proves no directory."""
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        _journal_file(themes_dir).unlink()
        assert th._read_record_recovering("lcars") is None
        assert not _record_file(themes_dir).exists() and not _prior_file(themes_dir).exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_the_journal_is_owner_only_and_never_read_as_a_record(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "stash-after")
        journal = _journal_file(themes_dir)
        assert stat.S_IMODE(journal.stat().st_mode) == 0o600
        body = json.loads(journal.read_text("utf-8"))
        assert sorted(body) == ["backup", "identity", "schema", "slug"]
        assert body["identity"][:2] == _ident(themes_dir / "lcars")
        assert sorted(p.name for p in (themes_dir / ".sources").iterdir()) == [
            "lcars.json.prior",
            "lcars.json.swap",
        ]
        assert theme_sources.read_record("lcars") is None

    def test_a_windows_journal_is_written_owner_only(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[dict[str, Any]] = []

        def _atomic_write(path: Path, content: str | bytes, **kw: Any) -> None:
            calls.append({"name": Path(path).name, **kw})
            Path(path).write_bytes(content if isinstance(content, bytes) else content.encode())

        monkeypatch.setattr(theme_sources, "IS_POSIX", False)
        monkeypatch.setattr(theme_sources, "atomic_write", _atomic_write)
        assert theme_sources.write_swap_journal("lcars", ".lcars.old-0123456789ab", [1, 2]) is True
        assert calls == [{"name": "lcars.json.swap", "restrict_to_owner": True}]

    @pytest.mark.asyncio
    async def test_the_list_runs_no_recovery_when_nothing_is_left_over(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        shutil.copytree(_pack(tmp_path / "b", slug="other"), themes_dir / "other")  # unrecorded

        def _no_recovery(slug: str) -> str:
            raise AssertionError(f"the list ran recovery for {slug}")

        monkeypatch.setattr(th, "_recover_stashed_record_locked", _no_recovery)
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200
        assert _installed_row(body["themes"])["refreshable"] is True
        assert _installed_row(body["themes"], "other")["refreshable"] is False

    @pytest.mark.asyncio
    async def test_the_live_record_wins_over_a_leftover(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "record-after", discards_fail=True)
        new = _record_file(themes_dir).read_bytes()
        assert _prior_file(themes_dir).exists() and _journal_file(themes_dir).exists()
        status, body = await _call("GET", "/api/themes", user=_OWNER)
        assert status == 200 and _installed_row(body["themes"])["refreshable"] is True
        assert _record_file(themes_dir).read_bytes() == new
        assert not _prior_file(themes_dir).exists() and not _journal_file(themes_dir).exists()

    @pytest.mark.asyncio
    async def test_delete_removes_the_leftovers_too(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _crash_at(themes_dir, tmp_path, monkeypatch, "record-after", discards_fail=True)
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and not (themes_dir / "lcars").exists()
        assert sorted(p.name for p in (themes_dir / ".sources").iterdir()) == []

    def test_a_stale_leftover_is_replaced_not_kept_beside_the_new_one(
        self, themes_dir: Path
    ) -> None:
        """Called directly (the install resolves leftovers first), setting a record
        aside over an older set-aside file replaces it: one per slug, never two."""
        d = themes_dir / ".sources"
        d.mkdir()
        (d / "lcars.json.prior").write_text("stale", encoding="utf-8")
        (d / "lcars.json").write_text("live", encoding="utf-8")
        assert theme_sources.stash_record_before_swap("lcars") is True
        assert sorted(p.name for p in d.iterdir()) == ["lcars.json.prior"]
        assert (d / "lcars.json.prior").read_text("utf-8") == "live"

    @pytest.mark.parametrize("failure", ["unlink-refused", "raises"])
    def test_a_failed_early_removal_never_leaves_the_old_record_on_the_new_pack(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        """The removal right after landing fails once. Refused by the OS, it logs and
        the install goes on: the new record is written and the backstop removes the
        set-aside file. Raising something else, it leaves the landed flag set, and the
        promotion's handler finds a directory that is not the journal's, so the file
        goes and the new pack stays unrecorded."""

        class _Injected(BaseException):
            pass

        a = _pack(tmp_path / "a", accent="#aaaaaa")
        assert th._do_install("local", {"path": str(a)})[2] == 200
        b = _pack(tmp_path / "b", accent="#bbbbbb")
        calls = [0]
        real_unlink_at, real_discard = (
            theme_sources._unlink_at,
            theme_sources.discard_stashed_record,
        )

        def _unlink_at(fd: int, name: str) -> None:
            # Refuse the first removal once B is at the slug: the early one. (The
            # stash's own clean-up of a stale file runs while A is still there.)
            if name.endswith(".json.prior") and _accent(themes_dir) == "#bbbbbb":
                calls[0] += 1
                if calls[0] == 1:
                    raise PermissionError(13, "Permission denied")
            real_unlink_at(fd, name)

        def _discard(slug: str) -> None:
            calls[0] += 1
            if calls[0] == 1:
                raise _Injected("the early removal failed")
            real_discard(slug)

        with monkeypatch.context() as m:
            if failure == "unlink-refused":
                m.setattr(theme_sources, "_unlink_at", _unlink_at)
                assert th._do_install("local", {"path": str(b)})[2] == 200
                assert _record(themes_dir)["path"] == str(b.resolve())
                assert calls[0] >= 2  # the early removal, then the backstop
            else:
                m.setattr(theme_sources, "discard_stashed_record", _discard)
                with pytest.raises(_Injected):
                    th._do_install("local", {"path": str(b)})
                assert not _record_file(themes_dir).exists()
        assert _accent(themes_dir) == "#bbbbbb" and not _prior_file(themes_dir).exists()
        assert not _journal_file(themes_dir).exists()
        recovered = th._read_record_recovering("lcars")
        if failure == "unlink-refused":
            assert recovered is not None and recovered["path"] == str(b.resolve())
        else:
            assert recovered is None


class TestDeleteReportsAKeptRecord:
    """Delete removes the pack and its source record in one critical section. When
    the record cannot be removed it says so (``theme_delete_incomplete``), and a
    retried Delete clears it even though the pack is already gone."""

    @pytest.mark.asyncio
    async def test_a_record_that_will_not_go_is_reported_and_a_retry_clears_it(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        real_unlink_at = theme_sources._unlink_at

        def _refuse(fd: int, name: str) -> None:
            if name == "lcars.json":
                raise PermissionError(13, "Permission denied")
            real_unlink_at(fd, name)

        with monkeypatch.context() as m:
            m.setattr(theme_sources, "_unlink_at", _refuse)
            status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 500 and out["code"] == "theme_delete_incomplete", out
        assert "source record" in out["error"] and str(themes_dir) not in out["error"]
        assert not (themes_dir / "lcars").exists() and _record_file(themes_dir).is_file()
        status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 200, out
        assert not _record_file(themes_dir).exists()
        status, out = await _call("DELETE", "/api/themes/lcars")
        assert status == 404

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    @pytest.mark.asyncio
    async def test_a_read_only_records_directory_is_reported(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("root unlinks whatever the directory's mode")
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        d = themes_dir / ".sources"
        os.chmod(d, stat.S_IRUSR | stat.S_IXUSR)
        try:
            status, out = await _call("DELETE", "/api/themes/lcars")
            assert status == 500 and out["code"] == "theme_delete_incomplete", out
            assert _record_file(themes_dir).is_file()
        finally:
            os.chmod(d, stat.S_IRWXU)
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and not _record_file(themes_dir).exists()

    @pytest.mark.asyncio
    async def test_a_retry_takes_the_slug_lock(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        shutil.rmtree(themes_dir / "lcars")
        held: list[bool] = []
        real_remove = theme_sources.remove_record

        def _remove(slug: str) -> bool:
            held.append(th._theme_install_lock(slug).locked())
            return real_remove(slug)

        monkeypatch.setattr(theme_sources, "remove_record", _remove)
        status, _ = await _call("DELETE", "/api/themes/lcars")
        assert status == 200 and held == [True] and not _record_file(themes_dir).exists()


class TestRefreshAdmissionOffTheLoop:
    @pytest.mark.asyncio
    async def test_admission_runs_in_the_executor_before_the_refresh(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Admission reads the governance profile store, which can be on a network
        data home, so it must not run on the event loop's thread."""
        import threading

        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        seen: list[tuple[str, str]] = []
        real_admission = th._theme_install_admission

        def _admission(tool_name: str = "api_themes_install") -> Any:
            seen.append((tool_name, threading.current_thread().name))
            return real_admission(tool_name)

        monkeypatch.setattr(th, "_theme_install_admission", _admission)
        loop_thread = threading.current_thread().name
        status, out = await _refresh()
        assert status == 200, out
        assert seen and seen[0][0] == "api_themes_refresh"
        assert seen[0][1] != loop_thread


class TestDigestOfNonUtf8Names:
    @pytest.mark.skipif(
        sys.platform in ("win32", "darwin"),
        reason="NTFS and APFS hold names as Unicode, so a name that is not UTF-8 cannot exist",
    )
    @pytest.mark.asyncio
    async def test_a_pack_with_a_name_that_is_not_utf8_installs_and_refreshes(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        from theme_install_helpers import _make_tiered

        src = _make_tiered(
            tmp_path,
            level=1,
            slug="lcars",
            extra={"styles/fonts/display.woff2": b"wOF2" + b"\x00" * 32},
        )
        raw = os.path.join(os.fsencode(src), b"styles", b"fonts", b"caf\xe9.woff2")
        try:
            with open(raw, "wb") as fh:
                fh.write(b"wOF2" + b"\x00" * 32)
        except OSError as exc:
            pytest.skip(f"this filesystem refuses a name that is not UTF-8: {exc}")
        digest = theme_sources.snapshot_digest(src)
        # The name is hashed as the bytes the filesystem holds.
        assert len(digest) == 64
        body = await _install({"type": "local", "path": str(src)})
        assert body["slug"] == "lcars"
        assert _record(themes_dir)["content_sha256"] == digest
        status, out = await _refresh()
        assert status == 200 and out["refresh"]["changed"] is False, out


class TestRefreshRenameOntoAnEditorTheme:
    @pytest.mark.asyncio
    async def test_a_rename_onto_an_editor_themes_slug_says_the_slug_changed(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack", accent="#111111")
        await _install({"type": "local", "path": str(src)})
        editor = themes_dir / "renamed.json"
        editor.write_text(json.dumps({"slug": "renamed", "name": "Mine"}), encoding="utf-8")
        before = editor.read_bytes()
        _pack(src, slug="renamed", name="Renamed", accent="#222222")
        status, out = await _refresh()
        assert status == 409 and out["code"] == "theme_refresh_slug_changed", out
        assert editor.read_bytes() == before
        assert _accent(themes_dir) == "#111111" and _record(themes_dir)["path"] == str(
            src.resolve()
        )


class TestUnchangedRefreshWithoutAWellFormedDigest:
    """Refresh compares ``content_sha256`` when a commit is missing (always, for a
    local folder). A record without a well-formed digest reads as not recorded, so
    an unchanged folder is never reported as updated."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("digest", [None, "", "A" * 64])
    async def test_an_unchanged_local_refresh_with_a_bad_digest_is_not_recorded(
        self, themes_dir: Path, allow_install: None, tmp_path: Path, digest: Any
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        record = _record(themes_dir)
        assert record["commit"] is None
        _record_file(themes_dir).write_text(
            json.dumps({**record, "content_sha256": digest}), encoding="utf-8"
        )
        status, out = await _refresh()
        assert status == 409 and out["code"] == "theme_source_not_recorded", out

    @pytest.mark.asyncio
    async def test_an_unchanged_local_refresh_with_its_own_digest_is_unchanged(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "a"))})
        status, out = await _refresh()
        assert status == 200 and out["refresh"]["changed"] is False, out


# ── Refresh: happy paths ───────────────────────────────────────────────────


class TestRefresh:
    @pytest.mark.asyncio
    async def test_local_refresh_picks_up_an_edit_then_reports_up_to_date(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack", accent="#111111")
        await _install({"type": "local", "path": str(src)})
        _pack(src, accent="#222222")

        status, body = await _refresh()
        assert status == 200, body
        assert _accent(themes_dir) == "#222222"
        assert body["refresh"]["changed"] is True and body["refresh"]["type"] == "local"
        assert os.path.samefile(body["refresh"]["path"], src)

        status, body = await _refresh()
        assert status == 200 and body["refresh"]["changed"] is False

    @pytest.mark.asyncio
    async def test_github_refresh_moves_the_recorded_commit(
        self, themes_dir: Path, allow_install: None, github_stub: dict[str, Any]
    ) -> None:
        _pack(github_stub["repo"], accent="#111111")
        await _install({"type": "github", "url": "https://github.com/o/r"})
        _pack(github_stub["repo"], accent="#222222")
        github_stub["commit"] = _SHA_B

        status, body = await _refresh()
        assert status == 200, body
        assert body["refresh"] == {
            "type": "github",
            "url": "https://github.com/o/r",
            "previous_commit": _SHA_A,
            "commit": _SHA_B,
            "changed": True,
        }
        assert _accent(themes_dir) == "#222222"
        assert _record(themes_dir)["commit"] == _SHA_B
        # The clone used the recorded URL, never anything from the request.
        assert github_stub["urls"] == ["https://github.com/o/r"] * 2

    @pytest.mark.asyncio
    async def test_same_commit_is_up_to_date(
        self, themes_dir: Path, allow_install: None, github_stub: dict[str, Any]
    ) -> None:
        _pack(github_stub["repo"])
        await _install({"type": "github", "url": "https://github.com/o/r"})
        status, body = await _refresh()
        assert status == 200 and body["refresh"]["changed"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("commit", ["main", "A" * 40])
    async def test_an_unchanged_github_refresh_with_a_bad_commit_is_not_recorded(
        self,
        themes_dir: Path,
        allow_install: None,
        github_stub: dict[str, Any],
        commit: str,
    ) -> None:
        """A commit no install could have written would make an unchanged repo read
        as "Updated" (two different commit strings); it reads as not recorded."""
        _pack(github_stub["repo"])
        await _install({"type": "github", "url": "https://github.com/o/r"})
        record = _record(themes_dir)
        _record_file(themes_dir).write_text(
            json.dumps({**record, "commit": commit}), encoding="utf-8"
        )
        status, body = await _refresh()
        assert status == 409 and body["code"] == "theme_source_not_recorded", body

    @pytest.mark.asyncio
    async def test_empty_object_body_is_accepted(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        status, _ = await _refresh(body={})
        assert status == 200


# ── Refresh against a real git repository ─────────────────────────────────


def _git(*args: str, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    env.update(git_maintenance_off_entries(env))
    out = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return out.stdout.strip()


@pytest.fixture
def bare_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """A local bare repository the clone is pointed at, and a work tree to commit to.

    ``_clone_github`` only accepts https github.com URLs, so the spawn argv is
    rewritten to the bare repository's ``file://`` URL; everything else (the
    real ``git clone --depth 1``, the real ``rev-parse HEAD``) runs unchanged.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    bare = tmp_path / "upstream.git"
    work = tmp_path / "work"
    bare.mkdir()
    _git("init", "--bare", "--quiet", str(bare), cwd=tmp_path)
    # A push starts receive-pack in the remote without our env (see git_maintenance_helpers).
    for key, value in GIT_MAINTENANCE_OFF_CONFIG:
        _git("config", key, value, cwd=bare)
    _git("init", "--quiet", str(work), cwd=tmp_path)
    url = bare.as_uri()

    def _spawn(argv: list[str], *a: object, **k: object) -> tuple[list[str], dict[str, str], None]:
        rewritten = [url if arg.startswith("https://github.com/") else arg for arg in argv]
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        env.update(git_maintenance_off_entries(env))
        return rewritten, env, None

    monkeypatch.setattr(th, "sandboxed_spawn_argv", _spawn)

    def _commit(accent: str) -> str:
        _pack(work, accent=accent)
        _git("add", "-A", cwd=work)
        _git("commit", "--quiet", "-m", accent, cwd=work)
        _git("push", "--quiet", "--force", str(bare), "HEAD:refs/heads/main", cwd=work)
        _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=bare)
        return _git("rev-parse", "HEAD", cwd=work)

    yield {"commit": _commit}


class TestRefreshRealGit:
    @pytest.mark.asyncio
    async def test_a_new_upstream_commit_is_fetched_and_recorded(
        self, themes_dir: Path, allow_install: None, bare_repo: dict[str, Any]
    ) -> None:
        commit_a = bare_repo["commit"]("#111111")
        await _install({"type": "github", "url": "https://github.com/o/r"})
        assert _record(themes_dir)["commit"] == commit_a

        commit_b = bare_repo["commit"]("#222222")
        status, body = await _refresh()

        assert status == 200, body
        assert body["refresh"]["previous_commit"] == commit_a
        assert body["refresh"]["commit"] == commit_b != commit_a
        assert body["refresh"]["changed"] is True
        assert _accent(themes_dir) == "#222222"
        assert _record(themes_dir)["commit"] == commit_b


# ── Refresh: refusals leave the pack and its record as they were ──────────


class TestRefreshRefusals:
    @pytest.mark.asyncio
    async def test_unknown_slug_is_404(self, themes_dir: Path, allow_install: None) -> None:
        status, body = await _refresh("nope")
        assert status == 404 and body["code"] == "theme_not_found"

    @pytest.mark.asyncio
    async def test_invalid_slug_is_400(self, themes_dir: Path, allow_install: None) -> None:
        status, body = await _refresh("Bad_Slug")
        assert status == 400 and body["code"] == "invalid_theme_slug"

    @pytest.mark.asyncio
    async def test_pack_without_a_record_is_409(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        shutil.copytree(_pack(tmp_path / "pack"), themes_dir / "lcars")
        status, body = await _refresh()
        assert status == 409 and body["code"] == "theme_source_not_recorded"

    @pytest.mark.asyncio
    async def test_zip_install_is_409(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        th._do_install("local", {"path": str(_pack(tmp_path / "pack"))}, record_type="zip")
        status, body = await _refresh()
        assert status == 409 and body["code"] == "theme_source_not_refreshable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"source": {"type": "github", "url": "https://github.com/evil/r"}},
            {"source": {"type": "local", "path": "/"}},
            {"anything": 1},
            ["not", "an", "object"],
        ],
    )
    async def test_a_body_is_refused_before_anything_is_fetched(
        self, themes_dir: Path, allow_install: None, github_stub: dict[str, Any], body: Any
    ) -> None:
        _pack(github_stub["repo"])
        await _install({"type": "github", "url": "https://github.com/o/r"})
        before = _record(themes_dir)
        status, out = await _refresh(body=body)
        assert status == 400 and out["code"] == "theme_refresh_body_not_accepted"
        assert github_stub["urls"] == ["https://github.com/o/r"]
        assert _record(themes_dir) == before

    @pytest.mark.asyncio
    async def test_malformed_json_body_is_400(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack"))})
        status, out = await _refresh(raw=b"{nope")
        assert status == 400 and out["code"] == "invalid_json"

    @pytest.mark.asyncio
    async def test_failed_clone_leaves_the_old_pack_and_record(
        self, themes_dir: Path, allow_install: None, github_stub: dict[str, Any]
    ) -> None:
        _pack(github_stub["repo"], accent="#111111")
        await _install({"type": "github", "url": "https://github.com/o/r"})
        before = _record(themes_dir)
        github_stub["fail"] = "git clone failed: repository not found"

        status, body = await _refresh()
        assert status == 400 and "repository not found" in body["error"]
        assert body["code"] == "theme_refresh_failed"
        assert _accent(themes_dir) == "#111111"
        assert _record(themes_dir) == before

    @pytest.mark.asyncio
    async def test_an_upstream_that_is_no_longer_a_valid_pack_changes_nothing(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack", accent="#111111")
        await _install({"type": "local", "path": str(src)})
        before = _record(themes_dir)
        (src / "variables.json").write_text("{}", encoding="utf-8")

        status, _ = await _refresh()
        assert status == 400
        assert _accent(themes_dir) == "#111111"
        assert _record(themes_dir) == before
        assert not list(themes_dir.glob(".install-staging-*"))

    @pytest.mark.asyncio
    async def test_an_upstream_rename_is_refused_not_forked(
        self, themes_dir: Path, allow_install: None, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack", accent="#111111")
        await _install({"type": "local", "path": str(src)})
        before = _record(themes_dir)
        _pack(src, slug="renamed", name="Renamed", accent="#222222")

        status, body = await _refresh()
        assert status == 409 and body["code"] == "theme_refresh_slug_changed"
        assert not (themes_dir / "renamed").exists()
        assert _accent(themes_dir) == "#111111"
        assert _record(themes_dir) == before
        assert not list(themes_dir.glob(".install-staging-*"))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tampered", "expected"),
        [
            ({"type": "github", "url": "http://github.com/o/r"}, "only https"),
            ({"type": "github", "url": "https://evil.example.com/o/r"}, "only https"),
            ({"type": "github", "url": "https://user:pw@github.com/o/r"}, "credentials"),
            ({"type": "local", "path": "~/.ssh"}, "not an allowed location"),
        ],
    )
    async def test_a_tampered_record_meets_the_install_checks(
        self,
        themes_dir: Path,
        allow_install: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        tampered: dict[str, str],
        expected: str,
    ) -> None:
        # `~` must name the same folder for `expanduser` and for the sensitive-path
        # gate's home anchor (`Path.home()`). On Windows both read USERPROFILE, never
        # HOME; with HOME alone, `~/.ssh` there named the runner's real profile, which
        # has no `.ssh`, so the refusal was "not a directory" before the gate ran.
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
        (tmp_path / "home" / ".ssh").mkdir(parents=True)
        assert Path("~/.ssh").expanduser() == tmp_path / "home" / ".ssh"
        await _install({"type": "local", "path": str(_pack(tmp_path / "pack", accent="#111111"))})
        rec = _record(themes_dir)
        rec.pop("path")
        rec.update(tampered)
        _record_file(themes_dir).write_text(json.dumps(rec), encoding="utf-8")

        status, body = await _refresh()
        assert status == 400
        assert expected in body["error"]
        assert _accent(themes_dir) == "#111111"
        # The refusal comes before the swap, so the (tampered) record is untouched.
        assert _record(themes_dir) == rec

    def test_refresh_racing_a_delete_does_not_resurrect_the_pack(
        self, themes_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        src = _pack(tmp_path / "pack")
        assert th._do_install("local", {"path": str(src)})[2] == 200
        previous = theme_sources.read_record("lcars")
        assert previous is not None
        real_copy = th._copy_installed_theme

        def _copy_then_delete(s: Path, d: Path) -> None:
            # A DELETE lands while the refresh is staging.
            real_copy(s, d)
            shutil.rmtree(themes_dir / "lcars")
            theme_sources.remove_record("lcars")

        monkeypatch.setattr(th, "_copy_installed_theme", _copy_then_delete)
        theme, err, status = th._do_install(
            "local", {"path": previous["path"]}, expected_slug="lcars", expected_record=previous
        )
        assert (theme, err, status) == (None, th._THEME_REFRESH_CONFLICT, 409)
        assert not (themes_dir / "lcars").exists()
        assert not _record_file(themes_dir).exists()
        assert not list(themes_dir.glob(".install-staging-*"))

    def test_a_reinstall_from_elsewhere_during_refresh_is_not_overwritten(
        self, themes_dir: Path, tmp_path: Path
    ) -> None:
        src = _pack(tmp_path / "pack")
        assert th._do_install("local", {"path": str(src)})[2] == 200
        previous = theme_sources.read_record("lcars")
        assert previous is not None
        other = _pack(tmp_path / "other", accent="#999999")
        assert th._do_install("local", {"path": str(other)})[2] == 200

        theme, err, status = th._do_install(
            "local", {"path": previous["path"]}, expected_slug="lcars", expected_record=previous
        )
        assert (err, status) == (th._THEME_REFRESH_CONFLICT, 409)
        assert _accent(themes_dir) == "#999999"


# ── Admission and access ───────────────────────────────────────────────────


class TestRefreshAdmission:
    @pytest.mark.asyncio
    async def test_a_session_refused_by_the_owner_gate_writes_no_admission_row(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The owner gate runs before the governance admission, so a session that is
        neither the owner nor a teammate is refused without an admission decision or an
        ``api_themes_refresh`` audit row."""
        import kiro_crew.sel as sel_mod
        from kiro_crew.shared_crew import owner, people

        rows: list[dict] = []

        class _Recorder:
            def log_governance_decision(self, **kw: object) -> None:
                rows.append(kw)

            def log_api_access(self, **kw: object) -> None:
                pass

        admissions: list[object] = []

        def _permits(*a: object, **k: object) -> _Allowed:
            admissions.append(a)
            return _Allowed()

        monkeypatch.setattr(sel_mod, "sel", lambda: _Recorder())
        monkeypatch.setattr(gov_mod, "governance_permits", _permits)
        people.reset_for_tests()
        owner.set_owner_subject("U0OWNER")
        try:
            app = web.Application()
            app["state"] = SimpleNamespace(owner_id="U0OWNER")
            request = make_mocked_request(
                "POST", "/api/themes/lcars/refresh", app=app, match_info={"slug": "lcars"}
            )
            request["app"] = ""
            request["is_dashboard_user"] = True
            request["user"] = "U0SOMEONEELSE"

            resp = await th.api_themes_refresh(request)
        finally:
            people.reset_for_tests()

        assert resp.status == 403
        assert json.loads(resp.body or b"{}").get("code") == "owner_only"
        assert admissions == []
        assert [r for r in rows if r.get("tool_name") == "api_themes_refresh"] == []

    @pytest.mark.asyncio
    async def test_policy_denial_is_403_and_audited_as_a_refresh(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.sel as sel_mod

        class _Denied:
            permitted = False
            rule = "capabilities.theme_install"
            layer = "policy"
            reason = "theme installs are disabled here"

        calls: list[dict] = []

        class _Recorder:
            def log_governance_decision(self, **kw: object) -> None:
                calls.append(kw)

        monkeypatch.setattr(sel_mod, "sel", lambda: _Recorder())
        monkeypatch.setattr(gov_mod, "governance_permits", lambda *a, **k: _Denied())

        status, body = await _refresh()
        assert status == 403 and body["error"] == "theme installs are disabled here"
        assert [(c["tool_name"], c["scope"], c["outcome"]) for c in calls] == [
            ("api_themes_refresh", "capabilities.theme_install", "denied")
        ]

    @pytest.mark.asyncio
    async def test_governance_failure_fails_closed(
        self, themes_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(*a: object, **k: object) -> object:
            raise RuntimeError("governance backend down")

        audits: list[tuple[str, str]] = []
        monkeypatch.setattr(gov_mod, "governance_permits", _boom)
        monkeypatch.setattr(
            th,
            "_audit_theme_install_governance",
            lambda outcome, decision, reason="", tool_name="": audits.append((outcome, tool_name)),
        )
        status, _ = await _refresh()
        assert status == 403
        assert audits == [("denied", "api_themes_refresh")]

    def test_the_route_is_not_reachable_with_the_internal_secret(self) -> None:
        path = "/api/themes/lcars/refresh"
        assert not internal_path_matches(path, _STRICT_INTERNAL_API_PATHS)
        assert not internal_path_matches(path, _MIXED_INTERNAL_API_PATHS)

    def test_the_route_is_registered(self) -> None:
        from kiro_crew.dashboard.routes import themes as theme_routes

        app = web.Application()
        theme_routes.register(app)
        routes = {
            (r.method, r.resource.canonical) for r in app.router.routes() if r.resource is not None
        }
        assert ("POST", "/api/themes/{slug}/refresh") in routes
