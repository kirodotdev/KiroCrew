"""Coverage tests for ``kiro_crew.dashboard.handlers.files``.

Targets the endpoints and error arms beyond the happy paths:

* ``/api/file-read`` — the ``resolve=1`` project-relative branch, the
  directory-vs-missing 404 discrimination, the HEAD probe, per-extension
  content types, the 512 KB truncation flag, and the read-failure 500.
* ``/api/file-write`` — body/schema rejection, the atomic
  mkstemp-then-``os.replace`` write, and the temp-file cleanup on failure.
* ``/api/file-raw`` — every magic-byte branch of the content sniffer plus the
  size, symlink and unrecognized-format refusals.
* ``/api/file-watch`` — the SSE prelude, the first change event, and the
  post-validation symlink-swap abort.
* ``/api/outbox`` and ``/api/outbox/{filename}`` — listing filters and the
  download refusals.
* ``/api/reveal`` — the ``action=open`` arms and the no-opener fallback.
* ``/api/upload`` and ``/api/screenshot`` — the non-macOS refusal, the refusal
  when the dialog binary does not resolve out of the trusted system directories,
  and, with a faked ``asyncio.create_subprocess_exec``, the success, cancel and
  timeout arms. No real process is ever spawned.
* ``/api/dashboard/config`` — the PUT field validation matrix and the
  cancellation audit arm.
* ``_content_matches_ext`` / ``_fuzzy_score`` — pure-function branches.

Every test either fakes the subprocess boundary or stays inside ``tmp_path``,
so nothing here depends on this machine having a display server, a sandbox
backend, or an ``open``/``xdg-open`` binary.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from redaction_structured_cases import github_classic
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import atomic_write as atomic_write_mod
from kiro_crew import pinned_fs, platform_compat
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("in_process_path_resolution")

# ``api_file_raw`` and ``api_file_download`` open with ``os.O_NOFOLLOW``, which
# only exists on POSIX; the whole code path is unreachable on Windows.
posix_only = pytest.mark.skipif(
    sys.platform == "win32",
    reason="os.O_NOFOLLOW does not exist on Windows, so this handler cannot run there",
)

# The pinned-publish branch needs a real parent descriptor, which the handler can
# only produce where the descriptor-relative walk exists -- forcing a capability
# probe cannot conjure ``os.O_DIRECTORY``. Derived from the probe rather than from
# ``sys.platform`` so the Windows-simulation tests that delete ``os.O_NOFOLLOW`` at
# runtime are covered by the same guard.
needs_pinned_walk = pytest.mark.skipif(
    not pinned_fs.supports_pinned_walk(),
    reason="platform without a descriptor-relative directory walk",
)

# ``pinned`` parametrization shared by the two publish-failure tests below.
_PUBLISH_BRANCHES = pytest.mark.parametrize(
    "pinned",
    [pytest.param(True, marks=needs_pinned_walk), pytest.param(False)],
    ids=["pinned", "by-name"],
)


@pytest.fixture()
def mock_sel():
    """Stub the SEL audit sink that every handler in this module writes to."""
    with patch("kiro_crew.dashboard.handlers.files._sel") as m:
        instance = MagicMock()
        m.return_value = instance
        yield instance


def _app(method: str, route: str, handler) -> web.Application:
    app = web.Application()
    app.router.add_route(method, route, handler)
    return as_owner(app)


def _get_app(route: str, handler) -> web.Application:
    app = web.Application()
    app.router.add_get(route, handler)  # allow_head=True → HEAD hits the same handler
    return as_owner(app)


# ── /api/file-read ──


# Every test below hands a real `tmp_path` to the file-read/write/watch
# endpoints, so it exercises a native Windows path on Windows and a POSIX one
# elsewhere. That works because `_FS_PATH_PATTERN` in validation.py -- the
# syntax gate FILE_READ_SCHEMA / FILE_WRITE_SCHEMA pin `path` to -- admits the
# `C:` drive prefix and the backslash separator alongside the POSIX shapes; without
# that, a Windows `tmp_path` is "invalid input" ahead of every branch under test.
class TestFileRead:
    @pytest.fixture(autouse=True)
    def _redaction_on(self, tmp_path, _floor_monkeypatch):
        """The owner's switch ships OFF, and OFF stands the credential pass down on
        the owner's own file view. These cases are about the pass, so it is ON here."""
        from kiro_crew.security import redaction_switch

        _floor_monkeypatch.setattr(
            redaction_switch, "_path", lambda: tmp_path / "redaction.json"
        )
        _floor_monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)

    @staticmethod
    def _client_app() -> web.Application:
        return _get_app("/api/file-read", files_mod.api_file_read)

    @pytest.mark.asyncio
    async def test_reads_text_and_defaults_to_text_plain(self, tmp_path, mock_sel):
        f = tmp_path / "notes.txt"
        f.write_text("hello there", encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            assert resp.status == 200
            assert resp.content_type == "text/plain"
            assert await resp.text() == "hello there"

    @pytest.mark.asyncio
    async def test_content_type_per_extension(self, tmp_path, mock_sel):
        cases = {
            "a.json": "application/json",
            "a.jsonl": "application/x-ndjson",
            "a.csv": "text/csv",
            "a.md": "text/markdown",
            "a.markdown": "text/markdown",
            "a.py": "text/plain",
        }
        async with TestClient(TestServer(self._client_app())) as client:
            for name, expected in cases.items():
                f = tmp_path / name
                f.write_text("x", encoding="utf-8")
                resp = await client.get("/api/file-read", params={"path": str(f)})
                assert resp.status == 200, name
                assert resp.content_type == expected, name

    @pytest.mark.asyncio
    async def test_truncates_at_cap_and_flags_it(self, tmp_path, mock_sel):
        f = tmp_path / "big.txt"
        f.write_text("a" * 512_001, encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["X-Truncated"] == "true"
            assert len(await resp.text()) == 512_000

    @pytest.mark.asyncio
    async def test_a_credential_straddling_the_read_cap_is_still_masked(self, tmp_path, mock_sel):
        """The redaction pass sees whole text and the cap cuts afterwards.

        A cut first severs a credential at the cap and serves its prefix as real
        bytes; whoever writes the file chooses the offset.
        """
        # A GitHub token with a valid checksum is redacted; an AWS key ID stays visible.
        secret = github_classic(seed=21)
        f = tmp_path / "padded.txt"
        # A blank before it: a token glued to a letter is no token by its format.
        padding = "a" * (files_mod._FILE_READ_CAP - 11) + " "
        f.write_bytes((padding + secret + "\nkeep\n").encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert secret[:10] not in body
        assert len(body) <= files_mod._FILE_READ_CAP

    @pytest.mark.asyncio
    async def test_redaction_shrinking_earlier_text_pulls_no_unmatched_tail_under_the_cap(
        self, tmp_path, mock_sel
    ):
        """The cut is in raw coordinates, not in the shorter redacted output.

        Long tokens near the top shrink by thousands of characters when masked;
        a cut of the redacted text at the cap would then reach raw text past the
        read window, where a key the read severed was never matched whole.
        """
        import base64

        def b64(raw: str) -> str:
            return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()

        # A signed JWT: a JSON payload object, each segment within the 2000-character
        # bound the rule table reads a JWT segment to.
        payload = b64('{"sub":"' + "x" * 1400 + '"}')
        jwt = b64('{"alg":"HS256","typ":"JWT"}') + "." + payload + "." + "s" * 43
        head = (jwt + "\n") * 4
        cap, margin = files_mod._FILE_READ_CAP, files_mod._STREAM_HOLDBACK_JWT_MAX
        secret = github_classic(seed=22)
        filler = "a" * (cap + margin - 6 - len(head))
        f = tmp_path / "shrink.txt"
        f.write_bytes((head + filler + secret + "\nkeep\n").encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert resp.headers["X-Redacted"] == "true"
        assert jwt not in body
        assert secret[:6] not in body
        assert len(body) <= cap

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before_cap", [4999, 100])
    async def test_a_jwt_longer_than_the_margin_straddling_the_cap_is_masked(
        self, tmp_path, mock_sel, before_cap
    ):
        """A token longer than the margin is masked wherever it crosses the cap.

        Its header may sit more than the margin before the cap, or its end may
        lie past the read, so no pass over the read sees it whole.
        """
        import base64

        def b64(raw: str) -> str:
            return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()

        # A signed JWT's payload is a JSON object.
        payload = b64('{"sub":"' + "x" * 4500 + '"}')
        jwt = b64('{"alg":"HS256","typ":"JWT"}') + "." + payload + "." + "s" * 43
        assert len(jwt) > files_mod._STREAM_HOLDBACK_JWT_MAX
        cap = files_mod._FILE_READ_CAP
        f = tmp_path / "long_jwt.txt"
        f.write_bytes(("a" * (cap - before_cap) + " " + jwt + "\nkeep\n").encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert jwt[:40] not in body
        assert len(body) <= cap

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before_cap", [9999, 8000])
    async def test_a_jwt_over_twice_the_margin_ending_inside_the_read_is_masked(
        self, tmp_path, mock_sel, before_cap
    ):
        """A JWT that crosses the cap and ends inside the read is seen whole once.

        The whole-read pass must hold the token in one redaction call, wherever
        below the cap it starts and however long it is.
        """
        import base64

        def b64(raw: str) -> str:
            return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()

        # A signed JWT's payload is a JSON object.
        payload = b64('{"sub":"' + "x" * 8500 + '"}')
        jwt = b64('{"alg":"HS256","typ":"JWT"}') + "." + payload + "." + "s" * 43
        cap, margin = files_mod._FILE_READ_CAP, files_mod._STREAM_HOLDBACK_JWT_MAX
        start = cap - before_cap
        assert len(jwt) > 2 * margin
        assert cap < start + len(jwt) < cap + margin
        raw = "a" * (start - 1) + " " + jwt + "\n" + "b\n" * 10_000
        f = tmp_path / "longer_jwt.txt"
        f.write_bytes(raw.encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert jwt[:40] not in body
        assert len(body) <= cap

    @pytest.mark.asyncio
    async def test_a_pem_block_below_the_cap_is_masked_and_keeps_the_body_whole(
        self, tmp_path, mock_sel
    ):
        """A key block well below the cap is masked and the body runs to the cap."""
        line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7" + "x" * 12
        # The markers are assembled so this file's own text carries no key marker.
        pem = (
            "-----BEGIN " + "PRIVATE KEY-----\n"
            + "\n".join([line] * 100)
            + "\n-----END " + "PRIVATE KEY-----\n"
        )
        cap = files_mod._FILE_READ_CAP
        raw = "a\n" * 50_000 + pem + "b\n" * 300_000
        f = tmp_path / "pem.txt"
        # Bytes, not text mode: Windows would write every "\n" as "\r\n".
        f.write_bytes(raw.encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert line[:20] not in body
        assert body.endswith("b\n" * 100)
        assert len(body) > cap - len(pem) - 8192

    @pytest.mark.asyncio
    async def test_a_jwt_run_the_read_cuts_off_is_withheld_whole(
        self, tmp_path, mock_sel, monkeypatch
    ):
        """A run with a JWT header that the read's end severs never reaches the body.

        The redactor is the identity here, so only the cut-back can keep it out.
        """
        seen: list[int] = []

        def recording(text: str) -> str:
            seen.append(len(text))
            return text

        monkeypatch.setattr(files_mod, "redact", recording)
        f = tmp_path / "eyj.txt"
        f.write_bytes(("a\n" + "eyJ" * 173_333 + "!").encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert body == "a\n"
        assert sorted(seen) == [2, files_mod._FILE_READ_CAP]

    @pytest.mark.asyncio
    async def test_a_run_without_a_jwt_header_across_the_cap_keeps_the_body_whole(
        self, tmp_path, mock_sel
    ):
        """An anchorless run across the cap is cut a holdback before the read's end."""
        f = tmp_path / "blob.txt"
        f.write_bytes(("A" * 600_000).encode("utf-8"))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            body = await resp.text()
        assert resp.status == 200
        assert resp.headers["X-Truncated"] == "true"
        assert body == "A" * files_mod._FILE_READ_CAP

    @pytest.mark.asyncio
    async def test_untruncated_file_has_no_flag(self, tmp_path, mock_sel):
        f = tmp_path / "small.txt"
        f.write_text("short", encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            assert "X-Truncated" not in resp.headers

    @pytest.mark.asyncio
    async def test_head_probe_reports_file_kind(self, tmp_path, mock_sel):
        f = tmp_path / "probe.md"
        f.write_text("# hi", encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.head("/api/file-read", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["X-Path-Kind"] == "file"

    @pytest.mark.asyncio
    async def test_directory_is_404_but_labelled_dir(self, tmp_path, mock_sel):
        d = tmp_path / "adir"
        d.mkdir()
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(d)})
            assert resp.status == 404
            assert resp.headers["X-Path-Kind"] == "dir"
            assert (await resp.json())["error"] == "is a directory"

    @pytest.mark.asyncio
    async def test_missing_path_is_404_labelled_missing(self, tmp_path, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": f"{tmp_path}/nope.txt"})
            assert resp.status == 404
            assert resp.headers["X-Path-Kind"] == "missing"
            assert (await resp.json())["error"] == "not found"

    @pytest.mark.asyncio
    async def test_schema_violation_is_400(self, mock_sel):
        # A newline in the path: FILE_READ_SCHEMA refuses it because it splits
        # the log line the path is written into. Ordinary punctuation is NOT a
        # violation -- a filename may legally hold it.
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read?path=/tmp/a%0Ab")
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid input"

    @pytest.mark.asyncio
    async def test_forbidden_path_is_400(self, tmp_path, mock_sel):
        f = tmp_path / "blocked.txt"
        f.write_text("x", encoding="utf-8")
        # Stubbed on the `handlers` package, not on `files_mod`: this endpoint
        # opens through the shared open-and-check prefix, which resolves the
        # validator through that package at call time (its documented
        # monkey-patch seam, kept for the circular import). Same spelling the
        # file-raw class below uses, for the same reason.
        with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=None):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-read", params={"path": str(f)})
                assert resp.status == 400
                assert (await resp.json())["error"] == "invalid or forbidden path"

    @pytest.mark.asyncio
    async def test_resolve_without_project_dir_is_400(self, mock_sel, monkeypatch):
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read?resolve=1&path=notes.md")
            assert resp.status == 400
            assert "no project dir" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_resolve_relative_path_against_project(self, tmp_path, mock_sel, monkeypatch):
        proj = tmp_path / "proj"
        proj.mkdir()
        (proj / "readme.md").write_text("# in project", encoding="utf-8")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read?resolve=1&path=readme.md")
            assert resp.status == 200
            assert await resp.text() == "# in project"

    @pytest.mark.asyncio
    async def test_resolve_escaping_project_is_400(self, tmp_path, mock_sel, monkeypatch):
        proj = tmp_path / "proj"
        proj.mkdir()
        (tmp_path / "outside.md").write_text("secret", encoding="utf-8")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read?resolve=1&path=../outside.md")
            assert resp.status == 400
            assert (await resp.json())["error"] == "path outside project directory"

    @pytest.mark.asyncio
    async def test_credentials_in_content_are_redacted(self, tmp_path, mock_sel):
        f = tmp_path / "creds.txt"
        secret = github_classic(seed=23)
        f.write_text(f"GITHUB_TOKEN={secret}\n", encoding="utf-8", newline="\n")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-read", params={"path": str(f)})
            assert resp.status == 200
            assert secret not in await resp.text()

    @pytest.mark.asyncio
    async def test_read_failure_is_500(self, tmp_path, mock_sel):
        f = tmp_path / "boom.txt"
        f.write_text("x", encoding="utf-8")
        with patch.object(files_mod, "redact", side_effect=RuntimeError("nope")):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-read", params={"path": str(f)})
                assert resp.status == 500
                assert (await resp.json())["error"] == "failed to read file"
        assert any(
            kw.get("outcome") == "failure"
            for _, kw in mock_sel.log_tool_invocation.call_args_list
        )


# ── /api/file-write ──


class TestFileWrite:
    @staticmethod
    def _client_app() -> web.Application:
        # Owner-gated route: the identity is plumbing so these tests stay on the
        # branch each one names (the gate itself: test_file_write_owner_gate.py).
        return as_owner(_app("POST", "/api/file-write", files_mod.api_file_write))

    @pytest.mark.asyncio
    async def test_writes_content_atomically(self, tmp_path, mock_sel):
        f = tmp_path / "doc.md"
        f.write_text("old", encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post(
                "/api/file-write", json={"path": str(f), "content": "brand new"}
            )
            assert resp.status == 200
            assert await resp.json() == {"ok": True}
        assert f.read_text(encoding="utf-8") == "brand new"
        # The mkstemp scratch file must not survive a successful replace.
        assert [p.name for p in tmp_path.iterdir()] == ["doc.md"]

    @pytest.mark.asyncio
    async def test_invalid_json_body_is_400(self, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post(
                "/api/file-write", data="not json", headers={"Content-Type": "application/json"}
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid JSON"

    @pytest.mark.asyncio
    async def test_non_object_body_is_400(self, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post("/api/file-write", json=["a", "list"])
            assert resp.status == 400
            assert (await resp.json())["error"] == "body must be a JSON object"

    @pytest.mark.asyncio
    async def test_schema_violation_is_400(self, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post(
                "/api/file-write", json={"path": "/tmp/a\nb", "content": "x"}
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid input"

    @pytest.mark.asyncio
    async def test_forbidden_path_is_400(self, tmp_path, mock_sel):
        f = tmp_path / "x.md"
        f.write_text("x", encoding="utf-8")
        with patch.object(files_mod, "_validate_dashboard_path", return_value=None):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.post(
                    "/api/file-write", json={"path": str(f), "content": "y"}
                )
                assert resp.status == 400
                assert (await resp.json())["error"] == "invalid or forbidden path"

    @pytest.mark.asyncio
    async def test_missing_file_is_404(self, tmp_path, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post(
                "/api/file-write", json={"path": f"{tmp_path}/absent.md", "content": "y"}
            )
            assert resp.status == 404
            assert (await resp.json())["error"] == "not found"

    @pytest.mark.asyncio
    async def test_copymode_failure_does_not_abort_the_write(self, tmp_path, mock_sel):
        """``shutil.copymode`` is best-effort: an OSError must not fail the save."""
        f = tmp_path / "modes.md"
        f.write_text("old", encoding="utf-8")
        with patch.object(shutil, "copymode", side_effect=OSError("no perms")):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.post(
                    "/api/file-write", json={"path": str(f), "content": "kept"}
                )
                assert resp.status == 200
        assert f.read_text(encoding="utf-8") == "kept"

    @pytest.mark.asyncio
    @_PUBLISH_BRANCHES
    async def test_replace_failure_is_500_and_cleans_up_temp(self, tmp_path, mock_sel, pinned):
        """A failed publish is a 500 that leaves the original intact and no temp.

        Runs over the pinned (``renameat``) and by-name (``os.replace``) branches. The
        probe is FORCED in both modules, since a patched ``os.rename`` is not in
        ``os.supports_dir_fd``; the ``_mkstemp_at`` spy proves which stager ran. The
        pinned case skips without ``os.O_DIRECTORY`` (Windows).
        """
        f = tmp_path / "doomed.md"
        f.write_text("original", encoding="utf-8")
        doomed = "rename" if pinned else "replace"
        with (
            patch.object(files_mod, "pinned_parent_replace_supported", lambda: pinned),
            patch.object(
                atomic_write_mod, "pinned_parent_replace_supported", lambda: pinned
            ),
            patch.object(
                atomic_write_mod, "_mkstemp_at", wraps=atomic_write_mod._mkstemp_at
            ) as staged_at,
            patch.object(os, doomed, side_effect=OSError(f"{doomed} failed")),
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.post(
                    "/api/file-write", json={"path": str(f), "content": "never lands"}
                )
                assert resp.status == 500
                assert (await resp.json())["error"] == "failed to write file"
        assert staged_at.call_count == (1 if pinned else 0)
        assert f.read_text(encoding="utf-8") == "original"
        assert [p.name for p in tmp_path.iterdir()] == ["doomed.md"]

    @pytest.mark.asyncio
    @_PUBLISH_BRANCHES
    async def test_temp_unlink_failure_still_reports_500(self, tmp_path, mock_sel, pinned):
        """A failing cleanup ``os.unlink`` is swallowed, so the caller still gets the 500.

        Proven on both branches (pinned passes ``dir_fd=``); see the sibling above.
        """
        f = tmp_path / "twice.md"
        f.write_text("original", encoding="utf-8")
        doomed = "rename" if pinned else "replace"
        with (
            patch.object(files_mod, "pinned_parent_replace_supported", lambda: pinned),
            patch.object(
                atomic_write_mod, "pinned_parent_replace_supported", lambda: pinned
            ),
            patch.object(
                atomic_write_mod, "_mkstemp_at", wraps=atomic_write_mod._mkstemp_at
            ) as staged_at,
            patch.object(os, doomed, side_effect=OSError(f"{doomed} failed")),
            patch.object(os, "unlink", side_effect=OSError("unlink failed")),
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.post(
                    "/api/file-write", json={"path": str(f), "content": "nope"}
                )
                assert resp.status == 500
        assert staged_at.call_count == (1 if pinned else 0)
        # The scratch file survives here precisely because unlink was blocked.
        leftovers = [p for p in tmp_path.iterdir() if p.name != "twice.md"]
        for p in leftovers:
            p.unlink()


# ── /api/file-raw ──


@posix_only
class TestFileRaw:
    @staticmethod
    def _client_app() -> web.Application:
        return _get_app("/api/file-raw", files_mod.api_file_raw)

    @pytest.mark.asyncio
    async def test_image_magic_bytes_drive_content_type(self, tmp_path, mock_sel):
        cases = {
            "a.png": (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, "image/png"),
            "a.jpg": (b"\xff\xd8\xff\xe0" + b"\x00" * 8, "image/jpeg"),
            "a87.gif": (b"GIF87a" + b"\x00" * 8, "image/gif"),
            "a89.gif": (b"GIF89a" + b"\x00" * 8, "image/gif"),
            "a.bmp": (b"BM" + b"\x00" * 12, "image/bmp"),
            "le.tiff": (b"II\x2a\x00" + b"\x00" * 8, "image/tiff"),
            "be.tiff": (b"MM\x00\x2a" + b"\x00" * 8, "image/tiff"),
            "a.ico": (b"\x00\x00\x01\x00" + b"\x00" * 8, "image/x-icon"),
            "a.webp": (b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 4, "image/webp"),
            "a.pdf": (b"%PDF-1.7\n" + b"\x00" * 4, "application/pdf"),
        }
        async with TestClient(TestServer(self._client_app())) as client:
            for name, (payload, expected) in cases.items():
                f = tmp_path / name
                f.write_bytes(payload)
                resp = await client.get("/api/file-raw", params={"path": str(f)})
                assert resp.status == 200, name
                assert resp.headers["Content-Type"] == expected, name
                assert resp.headers["X-Content-Type-Options"] == "nosniff"
                assert await resp.read() == payload, name

    @pytest.mark.asyncio
    async def test_bare_svg_gets_script_blocking_csp(self, tmp_path, mock_sel):
        f = tmp_path / "icon.svg"
        f.write_bytes(b"\xef\xbb\xbf  <svg xmlns='http://www.w3.org/2000/svg'/>")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "image/svg+xml"
            assert resp.headers["Content-Security-Policy"] == (
                "script-src 'none'; style-src 'unsafe-inline'; form-action 'none'; sandbox"
            )

    @pytest.mark.asyncio
    async def test_xml_prologue_svg_recognized(self, tmp_path, mock_sel):
        f = tmp_path / "declared.svg"
        f.write_bytes(b"<?xml version='1.0'?>\n<svg width='1' height='1'></svg>")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "image/svg+xml"

    @pytest.mark.asyncio
    async def test_unrecognized_content_is_403(self, tmp_path, mock_sel):
        f = tmp_path / "plain.png"  # lying extension; content decides
        f.write_bytes(b"just some text, not an image at all")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": str(f)})
            assert resp.status == 403
            assert "not a recognized format" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_riff_wave_audio_is_not_served_as_an_image(self, tmp_path, mock_sel):
        # RIFF alone is not WebP: the shared sniffer checks the form tag at
        # offset 8, so a WAVE audio file is not a recognized format here.
        f = tmp_path / "sound.webp"
        f.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 8)
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": str(f)})
            assert resp.status == 403
            assert "not a recognized format" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_a_truncated_png_signature_is_not_recognized(self, tmp_path, mock_sel):
        # The shared sniffer requires PNG's full 8-byte signature; the old
        # local table matched a 4-byte prefix. Aligning every consumer on the
        # canonical signature is the point of the de-duplication.
        f = tmp_path / "trunc.png"
        f.write_bytes(b"\x89PNGxxxx" + b"\x00" * 8)
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": str(f)})
            assert resp.status == 403

    @pytest.mark.asyncio
    async def test_forbidden_path_is_400(self, mock_sel):
        with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=None):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-raw?path=/tmp/whatever.png")
                assert resp.status == 400

    @pytest.mark.asyncio
    async def test_sensitive_path_is_403(self, tmp_path, mock_sel):
        f = tmp_path / "s.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\n")
        with patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-raw", params={"path": str(f)})
                assert resp.status == 403
                assert (await resp.json())["error"] == "sensitive path blocked"

    @pytest.mark.asyncio
    async def test_missing_path_is_404(self, tmp_path, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": f"{tmp_path}/gone.png"})
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_oversize_file_is_413(self, tmp_path, mock_sel, monkeypatch):
        f = tmp_path / "big.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        monkeypatch.setattr(files_mod, "_MAX_UPLOAD_BYTES", 8)
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-raw", params={"path": str(f)})
            assert resp.status == 413
            assert (await resp.json())["error"] == "file too large"

    @pytest.mark.asyncio
    async def test_symlink_is_refused_by_o_nofollow(self, tmp_path, mock_sel):
        target = tmp_path / "real.png"
        target.write_bytes(b"\x89PNG\r\n\x1a\n")
        link = tmp_path / "link.png"
        os.symlink(target, link)
        # Hand the handler the link itself: the real validator would have
        # realpath'd it away, and O_NOFOLLOW is what must catch it.
        with patch(
            "kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(link)
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-raw", params={"path": str(link)})
                assert resp.status == 403
                assert (await resp.json())["error"] == "symlinks not allowed"


# ── /api/file-watch ──


class TestFileWatch:
    @staticmethod
    def _client_app() -> web.Application:
        return _get_app("/api/file-watch", files_mod.api_file_watch)

    @pytest.mark.asyncio
    async def test_schema_violation_is_400(self, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-watch?path=/tmp/a%0Ab")
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid input"

    @pytest.mark.asyncio
    async def test_forbidden_path_is_400(self, tmp_path, mock_sel):
        f = tmp_path / "w.txt"
        f.write_text("x", encoding="utf-8")
        with patch.object(files_mod, "_validate_dashboard_path", return_value=None):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-watch", params={"path": str(f)})
                assert resp.status == 400
                assert (await resp.json())["error"] == "invalid or forbidden path"

    @pytest.mark.asyncio
    async def test_missing_path_is_404(self, tmp_path, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-watch", params={"path": f"{tmp_path}/absent.txt"})
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_streams_first_change_event(self, tmp_path, mock_sel):
        f = tmp_path / "live.md"
        f.write_text("first revision\n", encoding="utf-8", newline="\n")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/file-watch", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("text/event-stream")
            assert resp.headers["Cache-Control"] == "no-cache"
            chunk = await finished(resp.content.readuntil(b"\n\n"), "the first change event")
            payload = json.loads(chunk.decode("utf-8").split("data: ", 1)[1].strip())
            assert payload["content"] == "first revision\n"
            assert payload["mtime"] > 0
            resp.close()

    @pytest.mark.asyncio
    async def test_symlink_swapped_after_validation_aborts_stream(self, tmp_path, mock_sel):
        """The watcher re-resolves the path on every change and bails when the
        realpath moves, so a post-validation symlink swap cannot stream a
        different file's contents."""
        f = tmp_path / "swapped.md"
        f.write_text("content\n", encoding="utf-8", newline="\n")
        target = str(f)
        real_realpath = os.path.realpath
        seen: list[str] = []

        def fake_realpath(p, *a, **kw):
            if p == target:
                seen.append(p)
                # First resolution (the baseline) is honest; the second reports a
                # different destination, i.e. the link was repointed.
                return target if len(seen) == 1 else target + ".elsewhere"
            return real_realpath(p, *a, **kw)

        with (
            patch.object(files_mod, "_validate_dashboard_path", return_value=target),
            patch.object(os.path, "realpath", fake_realpath),
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/file-watch", params={"path": str(f)})
                assert resp.status == 200
                body = await finished(resp.content.read(), "the stream ending after the swap")
                # Stream ends without ever emitting the file's contents.
                assert body == b""
        assert len(seen) >= 2, "the watcher never re-resolved the path"
        assert any(
            kw.get("tool_name") == "file_watch" and kw.get("outcome") == "denied"
            for _, kw in mock_sel.log_tool_invocation.call_args_list
        )


# ── /api/outbox ──


@pytest.fixture()
def outbox(tmp_path):
    """A short, low-entropy outbox dir.

    ``tmp_path`` is not usable here: on macOS it carries high-entropy directory
    ids that trip ``redact_credentials()`` on the echoed path, so the handlers
    reject the fixture rather than the code under test. Same reasoning as
    ``test_outbox_binary.py``.
    """
    base = Path(tempfile.mkdtemp(prefix=SHORT_TMP_PREFIX + "files-", dir=short_tmp_base()))
    odir = base / "outbox"
    odir.mkdir()
    with patch("kiro_crew.config.loader.outbox_dir", return_value=odir):
        try:
            yield odir
        finally:
            shutil.rmtree(base, ignore_errors=True)


class TestOutboxList:
    @staticmethod
    def _client_app() -> web.Application:
        return _get_app("/api/outbox", files_mod.api_outbox_list)

    @pytest.mark.asyncio
    async def test_absent_outbox_returns_empty_list(self, outbox, mock_sel):
        outbox.rmdir()
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/outbox")
            assert resp.status == 200
            assert await resp.json() == {"files": []}

    @pytest.mark.asyncio
    async def test_lists_files_newest_first_and_skips_dirs(self, outbox, mock_sel):
        (outbox / "old.txt").write_text("old", encoding="utf-8")
        (outbox / "new.txt").write_text("new", encoding="utf-8")
        (outbox / "a_subdir").mkdir()
        os.utime(outbox / "old.txt", (1_600_000_000, 1_600_000_000))
        os.utime(outbox / "new.txt", (1_700_000_000, 1_700_000_000))
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/outbox")
            files = (await resp.json())["files"]
        assert [f["filename"] for f in files] == ["new.txt", "old.txt"]
        assert files[0]["size"] == len("new")
        assert files[0]["modified"] == 1_700_000_000

    @pytest.mark.asyncio
    async def test_filename_that_looks_like_a_credential_is_hidden(self, outbox, mock_sel):
        # A GitHub PAT-shaped name is rewritten by redact(), so the entry is
        # dropped rather than advertised over the API.
        secretish = github_classic(seed=31)
        (outbox / secretish).write_text("x", encoding="utf-8")
        (outbox / "ordinary.txt").write_text("x", encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.get("/api/outbox")
            names = {f["filename"] for f in (await resp.json())["files"]}
        assert names == {"ordinary.txt"}

    @pytest.mark.asyncio
    async def test_entry_removed_mid_scan_is_skipped(self, outbox, mock_sel):
        (outbox / "racey.txt").write_text("x", encoding="utf-8")
        (outbox / "stable.txt").write_text("x", encoding="utf-8")
        real_stat = Path.stat

        def flaky_stat(self, *a, **kw):
            if self.name == "racey.txt":
                raise FileNotFoundError(self.name)
            return real_stat(self, *a, **kw)

        with patch.object(Path, "stat", flaky_stat):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/outbox")
                names = {f["filename"] for f in (await resp.json())["files"]}
        assert names == {"stable.txt"}

    @pytest.mark.asyncio
    async def test_scan_runs_off_the_event_loop_thread(self, outbox, mock_sel):
        # The outbox grows with every file an agent sends, and a stat on a
        # mount that stopped answering blocks for as long as the kernel does:
        # on the loop that stalls every session, so the scan must not run there.
        (outbox / "kept.txt").write_text("kept", encoding="utf-8")
        (outbox / "a_subdir").mkdir()
        (outbox / github_classic(seed=32)).write_text("x", encoding="utf-8")
        loop_thread = threading.get_ident()
        scan_threads: set[int] = set()
        real_iterdir = Path.iterdir
        real_stat = Path.stat

        def tracked_iterdir(self):
            if self == outbox:
                scan_threads.add(threading.get_ident())
            return real_iterdir(self)

        def tracked_stat(self, *a, **kw):
            if outbox in (self, self.parent):
                scan_threads.add(threading.get_ident())
            return real_stat(self, *a, **kw)

        with (
            patch.object(Path, "iterdir", tracked_iterdir),
            patch.object(Path, "stat", tracked_stat),
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.get("/api/outbox")
                files = (await resp.json())["files"]
        assert [(f["filename"], f["size"]) for f in files] == [("kept.txt", len("kept"))]
        assert scan_threads, "the listing never scanned the outbox"
        assert loop_thread not in scan_threads


class TestOutboxDownload:
    """Driven by calling the handler directly: the refusals under test are keyed
    off ``match_info``, and routing a literal ``..`` through the client would be
    normalized away by the URL layer before the handler ever sees it."""

    @staticmethod
    def _request(filename: str, query: dict[str, str] | None = None):
        req = MagicMock()
        req.match_info = {"filename": filename}
        # A bare MagicMock answers headers.get("Range") with a truthy mock.
        req.headers = {}
        req.query = query or {}
        return req

    @staticmethod
    def _write_pdf(outbox) -> bytes:
        # Not valid UTF-8, so the route takes the binary branch a real PDF takes.
        body = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\n%%EOF\n"
        (outbox / "report.pdf").write_bytes(body)
        return body

    @pytest.mark.asyncio
    async def test_pdf_is_served_inline_by_default(self, outbox, mock_sel):
        body = self._write_pdf(outbox)
        resp = await files_mod.api_outbox_download(self._request("report.pdf"))
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "application/pdf"
        assert resp.headers["Content-Disposition"] == "inline; filename*=UTF-8''report.pdf"
        assert resp.body == body

    @pytest.mark.asyncio
    async def test_download_flag_serves_an_inline_type_as_attachment(self, outbox, mock_sel):
        body = self._write_pdf(outbox)
        resp = await files_mod.api_outbox_download(
            self._request("report.pdf", {"download": "1"})
        )
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "application/pdf"
        assert resp.headers["Content-Disposition"] == "attachment; filename*=UTF-8''report.pdf"
        assert resp.body == body

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", ["0", "true", "", "yes"])
    async def test_only_download_1_changes_the_disposition(self, outbox, mock_sel, value):
        self._write_pdf(outbox)
        resp = await files_mod.api_outbox_download(
            self._request("report.pdf", {"download": value})
        )
        assert resp.headers["Content-Disposition"].startswith("inline;")

    @pytest.mark.asyncio
    async def test_download_flag_keeps_every_refusal(self, outbox, mock_sel):
        (outbox.parent / "escape.txt").write_text("secret", encoding="utf-8")
        (outbox / "leak.txt").write_text(github_classic(seed=33), encoding="utf-8")
        flag = {"download": "1"}
        escaped = await files_mod.api_outbox_download(self._request("../escape.txt", flag))
        assert escaped.status == 403
        leaked = await files_mod.api_outbox_download(self._request("leak.txt", flag))
        assert leaked.status == 400

    @pytest.mark.asyncio
    async def test_traversal_out_of_outbox_is_403(self, outbox, mock_sel):
        (outbox.parent / "escape.txt").write_text("secret", encoding="utf-8")
        resp = await files_mod.api_outbox_download(self._request("../escape.txt"))
        assert resp.status == 403
        assert json.loads(resp.body)["error"] == "forbidden"

    @pytest.mark.asyncio
    async def test_oversize_file_is_413(self, outbox, mock_sel):
        from kiro_crew.hooks import FileTooLargeError

        (outbox / "huge.txt").write_text("x", encoding="utf-8")
        with patch(
            "kiro_crew.hooks.safe_read_file_bytes",
            side_effect=FileTooLargeError("file exceeds 50 MB"),
        ):
            resp = await files_mod.api_outbox_download(self._request("huge.txt"))
        assert resp.status == 413
        assert "50 MB" in json.loads(resp.body)["error"]

    @pytest.mark.asyncio
    async def test_unreadable_file_is_403(self, outbox, mock_sel):
        (outbox / "denied.txt").write_text("x", encoding="utf-8")
        with patch("kiro_crew.hooks.safe_read_file_bytes", return_value=None):
            resp = await files_mod.api_outbox_download(self._request("denied.txt"))
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_credential_bearing_text_aborts_download(self, outbox, mock_sel):
        (outbox / "leak.txt").write_text(github_classic(seed=34), encoding="utf-8")
        resp = await files_mod.api_outbox_download(self._request("leak.txt"))
        assert resp.status == 400
        assert "redacted" in json.loads(resp.body)["error"]

    @pytest.mark.asyncio
    async def test_text_is_served_as_attachment(self, outbox, mock_sel):
        (outbox / "report.md").write_text("# clean report\n", encoding="utf-8", newline="\n")
        resp = await files_mod.api_outbox_download(self._request("report.md"))
        assert resp.status == 200
        assert resp.headers["Content-Disposition"].startswith("attachment;")
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.body == b"# clean report\n"

    @pytest.mark.asyncio
    async def test_svg_is_never_served_inline(self, outbox, mock_sel):
        (outbox / "logo.svg").write_text("<svg/>", encoding="utf-8")
        resp = await files_mod.api_outbox_download(self._request("logo.svg"))
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "image/svg+xml"
        assert resp.headers["Content-Disposition"].startswith("attachment;")


# ── /api/reveal ──


class TestRevealPath:
    @staticmethod
    def _client_app() -> web.Application:
        return _app("POST", "/api/reveal", files_mod.api_reveal_path)

    @pytest.mark.asyncio
    async def test_invalid_json_body_is_400(self, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post(
                "/api/reveal", data="{", headers={"Content-Type": "application/json"}
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid JSON"

    @pytest.mark.asyncio
    async def test_traversal_in_path_is_400(self, mock_sel):
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post("/api/reveal", json={"path": "/tmp/../etc/hosts"})
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid path"

    @pytest.mark.asyncio
    async def test_open_action_rejects_non_regular_file(self, tmp_path, mock_sel):
        d = tmp_path / "adir"
        d.mkdir()
        async with TestClient(TestServer(self._client_app())) as client:
            resp = await client.post("/api/reveal", json={"path": str(d), "action": "open"})
            assert resp.status == 400
            assert (await resp.json())["error"] == "not a regular file"

    @pytest.mark.asyncio
    async def test_open_action_hands_the_file_itself_to_the_launcher(
        self, tmp_path, mock_sel
    ):
        f = tmp_path / "doc.pdf"
        f.write_text("x", encoding="utf-8")
        with (
            patch("sys.platform", "linux"),
            patch(
                "kiro_crew.dashboard.handlers.files.platform_compat.open_with_default_app",
                return_value=True,
            ) as launch,
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.post(
                    "/api/reveal", json={"path": str(f), "action": "open"}
                )
                assert resp.status == 200
                assert await resp.json() == {"ok": True}
        # A distinct verb: this one deliberately RUNS the file, so it must not be
        # confused with revealing it.
        launch.assert_called_once_with(str(f))

    @pytest.mark.asyncio
    async def test_open_action_on_windows_keeps_the_clipboard_answer(
        self, tmp_path, mock_sel
    ):
        # Launching a request-supplied path by its file association is an
        # execution sink, so Windows deliberately has no launcher for this action.
        f = tmp_path / "doc.pdf"
        f.write_text("x", encoding="utf-8")
        async with TestClient(TestServer(self._client_app())) as client:
            with patch.object(platform_compat, "IS_WINDOWS", True):
                resp = await client.post(
                    "/api/reveal", json={"path": str(f), "action": "open"}
                )
                assert resp.status == 200
                # Windows has no launch-by-association verb, so the local grant
                # degrades to the clipboard: `copy` carries the path to write.
                assert await resp.json() == {"ok": True, "copy": str(f)}

    @pytest.mark.asyncio
    async def test_reveal_hands_the_file_itself_to_the_helper(
        self, tmp_path, mock_sel
    ):
        f = tmp_path / "doc.pdf"
        f.write_text("x", encoding="utf-8")
        with (
            patch("sys.platform", "darwin"),
            patch(
                "kiro_crew.dashboard.handlers.files.platform_compat.reveal_in_file_manager",
                return_value=True,
            ) as reveal,
        ):
            async with TestClient(TestServer(self._client_app())) as client:
                resp = await client.post("/api/reveal", json={"path": str(f)})
                assert resp.status == 200
        reveal.assert_called_once_with(str(f))

    @pytest.mark.asyncio
    async def test_a_launcher_that_does_not_start_falls_back_to_the_clipboard(
        self, tmp_path, mock_sel
    ):
        # False covers both "no launcher on this host" and "present but refused to
        # run" — a click in the file viewer must not become a 500 either way.
        f = tmp_path / "doc.pdf"
        f.write_text("x", encoding="utf-8")
        for platform, action in (
            ("darwin", "reveal"),
            ("linux", "reveal"),
            ("win32", "reveal"),
            ("linux", "open"),
        ):
            with (
                patch("sys.platform", platform),
                patch(
                    "kiro_crew.dashboard.handlers.files.platform_compat.reveal_in_file_manager",
                    return_value=False,
                ),
                patch(
                    "kiro_crew.dashboard.handlers.files.platform_compat.open_with_default_app",
                    return_value=False,
                ),
            ):
                async with TestClient(TestServer(self._client_app())) as client:
                    resp = await client.post(
                        "/api/reveal", json={"path": str(f), "action": action}
                    )
                    assert resp.status == 200, f"{platform}/{action} should not 500"
                    # A local grant whose host had no working file manager
                    # degrades to the clipboard: `copy` carries the path to write.
                    assert await resp.json() == {"ok": True, "copy": str(f)}

    @pytest.mark.asyncio
    async def test_clipboard_fallback_is_still_audited(self, tmp_path, mock_sel):
        # The clipboard answer is a GRANTED decision whose host had no file
        # manager, so it belongs in the SEL log like any other allowed reveal —
        # an early return here would drop it.
        f = tmp_path / "doc.pdf"
        f.write_text("x", encoding="utf-8")
        for action in ("reveal", "open"):
            mock_sel.log_tool_invocation.reset_mock()
            with (
                patch("sys.platform", "linux"),
                patch(
                    "kiro_crew.dashboard.handlers.files.platform_compat.reveal_in_file_manager",
                    return_value=False,
                ),
                patch(
                    "kiro_crew.dashboard.handlers.files.platform_compat.open_with_default_app",
                    return_value=False,
                ),
            ):
                async with TestClient(TestServer(self._client_app())) as client:
                    resp = await client.post(
                        "/api/reveal", json={"path": str(f), "action": action}
                    )
                    assert resp.status == 200
                    assert await resp.json() == {"ok": True, "copy": str(f)}
            mock_sel.log_tool_invocation.assert_called_once_with(
                session_key="api", source="api", tool_name="reveal_path",
                outcome="success", resources=str(f), metadata={"action": action},
            )


class _FakeProc:
    """Stand-in for ``asyncio.subprocess.Process``.

    No process is spawned. ``fail_first`` makes the first await raise
    ``TimeoutError`` so the handler's ``asyncio.wait_for`` arm is reached without
    a real 120-second wait; ``kill_raises`` drives the ``ProcessLookupError``
    branch of the cleanup.
    """

    def __init__(self, stdout: bytes = b"", *, fail_first: bool = False,
                 kill_raises: bool = False) -> None:
        self._stdout = stdout
        self._fail_first = fail_first
        self._kill_raises = kill_raises
        self.killed = False
        self.awaits = 0

    async def communicate(self):
        self.awaits += 1
        if self._fail_first and self.awaits == 1:
            raise asyncio.TimeoutError
        return self._stdout, b""

    async def wait(self):
        self.awaits += 1
        if self._fail_first and self.awaits == 1:
            raise asyncio.TimeoutError
        return 0

    def kill(self):
        self.killed = True
        if self._kill_raises:
            raise ProcessLookupError


@pytest.fixture()
def trusted_dialog_bin(monkeypatch):
    """Resolve the dialog binaries without probing this host.

    Both handlers pin their binary to the fixed system directories, and the
    machine running these tests holds neither one there, so a darwin-simulating
    test would otherwise land on the unavailable arm instead of the spawn.
    """
    monkeypatch.setattr(
        platform_compat, "trusted_system_bin", lambda name: f"/usr/bin/{name}"
    )


class TestNativePickers:
    @pytest.mark.asyncio
    async def test_upload_is_refused_off_macos(self, mock_sel):
        with patch("sys.platform", "linux"):
            async with TestClient(
                TestServer(_app("POST", "/api/upload", files_mod.api_upload))
            ) as client:
                resp = await client.post("/api/upload")
                assert resp.status == 400
                assert "only available on macOS" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_upload_is_refused_when_osascript_is_not_trusted(self, mock_sel, monkeypatch):
        """An osascript that does not resolve out of the trusted directories is a
        refusal, not a bare-name spawn: PATH can lead with an agent-writable
        directory, so the bare name is exactly what must never run."""
        monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda name: None)
        spawn = AsyncMock()
        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/upload", files_mod.api_upload))
            ) as client:
                resp = await client.post("/api/upload")
                assert resp.status == 501
                body = await resp.json()
                assert body["code"] == "file_picker_unavailable"
                assert "unavailable" in body["error"]
        spawn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_screenshot_is_refused_when_screencapture_is_not_trusted(
        self, mock_sel, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(files_mod, "_SCREENSHOT_DIR", tmp_path / "shots")
        monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda name: None)
        spawn = AsyncMock()
        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/screenshot", files_mod.api_screenshot))
            ) as client:
                resp = await client.post("/api/screenshot")
                assert resp.status == 501
                body = await resp.json()
                assert body["code"] == "screenshot_unavailable"
                assert "unavailable" in body["error"]
        spawn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_upload_returns_selected_paths(self, mock_sel, trusted_dialog_bin):
        proc = _FakeProc(stdout=b"/Users/x/a.png\n\n/Users/x/b.txt\n")
        with (
            patch("sys.platform", "darwin"),
            patch(
                "asyncio.create_subprocess_exec", AsyncMock(return_value=proc)
            ) as spawn,
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/upload", files_mod.api_upload))
            ) as client:
                resp = await client.post("/api/upload")
                assert resp.status == 200
                assert (await resp.json())["paths"] == ["/Users/x/a.png", "/Users/x/b.txt"]
        assert spawn.await_args.args[0] == "/usr/bin/osascript"

    @pytest.mark.asyncio
    async def test_upload_cancelled_dialog_returns_no_paths(self, mock_sel, trusted_dialog_bin):
        proc = _FakeProc(stdout=b"\n  \n")
        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/upload", files_mod.api_upload))
            ) as client:
                resp = await client.post("/api/upload")
                assert await resp.json() == {"paths": []}

    @pytest.mark.asyncio
    async def test_upload_timeout_kills_dialog_and_returns_504(self, mock_sel, trusted_dialog_bin):
        proc = _FakeProc(fail_first=True, kill_raises=True)
        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/upload", files_mod.api_upload))
            ) as client:
                resp = await client.post("/api/upload")
                assert resp.status == 504
                assert (await resp.json())["error"] == "Finder dialog timed out"
        assert proc.killed

    @pytest.mark.asyncio
    async def test_screenshot_is_refused_off_macos(self, mock_sel):
        with patch("sys.platform", "linux"):
            async with TestClient(
                TestServer(_app("POST", "/api/screenshot", files_mod.api_screenshot))
            ) as client:
                resp = await client.post("/api/screenshot")
                assert resp.status == 400
                assert "only available on macOS" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_screenshot_returns_captured_path(self, tmp_path, mock_sel, monkeypatch,
                                                    trusted_dialog_bin):
        shots = tmp_path / "screenshots"
        monkeypatch.setattr(files_mod, "_SCREENSHOT_DIR", shots)
        captured: dict[str, tuple] = {}

        async def fake_exec(*argv, **kwargs):
            captured["argv"] = argv
            # screencapture writes the file itself; mimic that side effect.
            Path(argv[2]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return _FakeProc()

        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", fake_exec),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/screenshot", files_mod.api_screenshot))
            ) as client:
                resp = await client.post("/api/screenshot")
                assert resp.status == 200
                path = (await resp.json())["path"]
        assert captured["argv"][:2] == ("/usr/bin/screencapture", "-i")
        assert Path(path).parent == shots
        assert Path(path).read_bytes().startswith(b"\x89PNG")

    @pytest.mark.asyncio
    async def test_screenshot_user_cancel_returns_empty_path(self, tmp_path, mock_sel,
                                                             monkeypatch, trusted_dialog_bin):
        monkeypatch.setattr(files_mod, "_SCREENSHOT_DIR", tmp_path / "shots")
        with (
            patch("sys.platform", "darwin"),
            patch(
                "asyncio.create_subprocess_exec", AsyncMock(return_value=_FakeProc())
            ),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/screenshot", files_mod.api_screenshot))
            ) as client:
                resp = await client.post("/api/screenshot")
                # No file was written, so the user dismissed the crosshair.
                assert await resp.json() == {"path": ""}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved", [True, False], ids=["saved", "cancelled"])
    async def test_screenshot_fs_calls_run_off_the_event_loop_thread(
        self, tmp_path, mock_sel, monkeypatch, trusted_dialog_bin, saved
    ):
        # The screenshots directory lives in the data home, and a mkdir or stat
        # on a mount that stopped answering blocks for as long as the kernel
        # does: on the loop that stalls every session, so neither may run there.
        shots = tmp_path / "screenshots"
        monkeypatch.setattr(files_mod, "_SCREENSHOT_DIR", shots)
        loop_thread = threading.get_ident()
        fs_threads: dict[str, set[int]] = {"mkdir": set(), "exists": set()}
        real_mkdir = Path.mkdir
        real_exists = Path.exists

        def tracked_mkdir(self, *a, **kw):
            if self == shots:
                fs_threads["mkdir"].add(threading.get_ident())
            return real_mkdir(self, *a, **kw)

        def tracked_exists(self, *a, **kw):
            if self.parent == shots:
                fs_threads["exists"].add(threading.get_ident())
            return real_exists(self, *a, **kw)

        async def fake_exec(*argv, **kwargs):
            if saved:
                Path(argv[2]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return _FakeProc()

        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", fake_exec),
            patch.object(Path, "mkdir", tracked_mkdir),
            patch.object(Path, "exists", tracked_exists),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/screenshot", files_mod.api_screenshot))
            ) as client:
                resp = await client.post("/api/screenshot")
                assert resp.status == 200
                path = (await resp.json())["path"]
        if saved:
            assert Path(path).parent == shots
        else:
            assert path == ""
        for call, threads in fs_threads.items():
            assert threads, f"the handler never ran {call} on the screenshots directory"
            assert loop_thread not in threads, f"{call} ran on the event loop thread"

    @pytest.mark.asyncio
    async def test_screenshot_timeout_returns_504(self, tmp_path, mock_sel, monkeypatch,
                                                  trusted_dialog_bin):
        monkeypatch.setattr(files_mod, "_SCREENSHOT_DIR", tmp_path / "shots")
        proc = _FakeProc(fail_first=True)
        with (
            patch("sys.platform", "darwin"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)),
        ):
            async with TestClient(
                TestServer(_app("POST", "/api/screenshot", files_mod.api_screenshot))
            ) as client:
                resp = await client.post("/api/screenshot")
                assert resp.status == 504
                assert (await resp.json())["error"] == "screenshot timed out"
        assert proc.killed


# ── /api/dashboard/config ──


@pytest.fixture()
def cfg_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=p):
        yield p


@pytest.fixture()
def config_client_app(cfg_file, mock_sel) -> web.Application:
    """The endpoint under an OWNER caller, so the body-validation paths are reachable.

    The owner gate reads ``request.app["state"]`` and the token claims; without both
    every PUT answers 403. ``owner_id = ""`` is the standalone-local shape; a test that
    wants a non-owner sends ``X-Test-User``.
    """

    class _State:
        owner_id = ""

    @web.middleware
    async def _identity(request, handler):
        request["user"] = request.headers.get("X-Test-User", "local-app")
        request["app"] = request.headers.get("X-Test-App", "")
        return await handler(request)

    app = web.Application(middlewares=[_identity])
    app["state"] = _State()
    app.router.add_get("/api/dashboard/config", files_mod.api_dashboard_config)
    app.router.add_put("/api/dashboard/config", files_mod.api_dashboard_config)
    return app


class TestDashboardConfigPutOwnerGate:
    """The PUT gate fires ahead of body parsing and ahead of the config load."""

    @pytest.mark.asyncio
    async def test_non_owner_put_is_refused(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config",
                json={"gitlab_hosts": ["gitlab.example.com"]},
                headers={"X-Test-User": "someone-else"},
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "owner_only"

    @pytest.mark.asyncio
    async def test_non_owner_is_refused_before_the_body_is_parsed(self, config_client_app):
        """A body that would 400 still answers 403: the gate runs first.

        This is the observable form of "the gate fires BEFORE config-load I/O" —
        an unparseable body cannot reach the 400 branch, so nothing downstream of
        the gate ran.
        """
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config",
                data="{",
                headers={
                    "Content-Type": "application/json",
                    "X-Test-User": "someone-else",
                },
            )
            assert resp.status == 403

    @pytest.mark.asyncio
    async def test_get_stays_open_to_non_owner(self, config_client_app):
        """Only PUT is gated — the settings UI polls GET on an interval."""
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.get(
                "/api/dashboard/config", headers={"X-Test-User": "someone-else"}
            )
            assert resp.status == 200


class TestDashboardConfigPut:
    @pytest.mark.asyncio
    async def test_invalid_json_is_400(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config",
                data="{",
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid JSON"

    @pytest.mark.asyncio
    async def test_non_object_body_is_400(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json=[1, 2, 3])
            assert resp.status == 400
            assert "must be a JSON object" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_unknown_field_is_rejected(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"nope": 1})
            assert resp.status == 400
            assert "Unknown fields" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_deprecated_and_read_only_keys_are_dropped_not_rejected(
        self, config_client_app
    ):
        """The settings UI PUTs back everything the GET returned, so a removed
        key and a read-only key must be ignored rather than 400 the whole save."""
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config",
                json={
                    "tail_fork_head_handling": "whatever",
                    "gitlab_hosts": ["gitlab.example.com"],
                    "jira_hosts": ["jira.example.com"],
                    "session_grid": True,
                },
            )
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_grid"] is True
        # Read-only fields were not persisted from the PUT body.
        assert got["gitlab_hosts"] == []
        assert got["jira_hosts"] == []

    @pytest.mark.asyncio
    async def test_link_patterns_round_trip(self, config_client_app):
        rules = [{"pattern": r"\bPROJ-\d+\b", "url": "https://tracker.example.com/browse/{match}"}]
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"link_patterns": rules})
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["link_patterns"] == rules

    @pytest.mark.asyncio
    async def test_link_patterns_preserve_pattern_whitespace_exactly(self, config_client_app):
        # Whitespace in a regex is load-bearing: `PROJ-\d+ ` (trailing space)
        # matches different text than `PROJ-\d+`. Neither the PUT handler nor
        # the load-time coercer may strip it -- trimming is for blank-DETECTION
        # only. Silent stripping broadened the stored pattern (mints links the
        # operator never wrote); the two edge-space twins below are DIFFERENT
        # regexes and must both survive, not collapse into the dedup 400.
        rules = [
            {"pattern": r"PROJ-\d+ ", "url": "https://one.example/{match}"},
            {"pattern": r"PROJ-\d+", "url": "https://two.example/{match}"},
            {"pattern": r" ID-\d+", "url": "https://three.example/{match}"},
        ]
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"link_patterns": rules})
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        # Byte-exact round trip through PUT -> disk -> coercer -> GET.
        assert got["link_patterns"] == rules

    @pytest.mark.asyncio
    async def test_link_patterns_accept_mixed_case_scheme(self, config_client_app):
        # The editor validates with the browser's URL parser, whose scheme is
        # case-insensitive -- `HTTPS://x/{match}` passes the inline check, so
        # the PUT (and the load coercer) must accept it too or the save dies
        # with no inline warning. Stored byte-exactly, normalised nowhere.
        rules = [{"pattern": r"\bCASE-\d+\b", "url": "HTTPS://tracker.example.com/browse/{match}"}]
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"link_patterns": rules})
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["link_patterns"] == rules

    @pytest.mark.asyncio
    async def test_link_patterns_rejects_malformed(self, config_client_app):
        bad_bodies = [
            {"link_patterns": "not-a-list"},
            {"link_patterns": ["not-a-dict"]},
            {"link_patterns": [{"pattern": "", "url": "https://x.example/{match}"}]},
            {"link_patterns": [{"pattern": "ok", "url": "javascript:alert(1)"}]},
            {"link_patterns": [{"pattern": "ok", "url": "https://x.example/no-placeholder"}]},
            {"link_patterns": [{"pattern": "ok", "url": "https://x.example/{match}"}] * 51},
            {"link_patterns": [{"pattern": "a" * 301, "url": "https://x.example/{match}"}]},
            # Duplicate patterns: the load-time coercer keeps only the first,
            # so accepting both would persist a rule that GET then omits and a
            # later editor save would silently drop from disk. Distinct urls
            # under the same pattern are still one duplicate.
            {
                "link_patterns": [
                    {"pattern": r"\bDUP-\d+\b", "url": "https://one.example/{match}"},
                    {"pattern": r"\bDUP-\d+\b", "url": "https://two.example/{match}"},
                ]
            },
            # Renderer parity: normaliseHref refuses userinfo and a '{match}'
            # in the authority (the token could steer the host), so accepting
            # these would store rules that never linkify and show no warning.
            {"link_patterns": [{"pattern": "ok", "url": "https://{match}.example.com/x"}]},
            {"link_patterns": [{"pattern": "ok", "url": "https://user:pw@x.example/{match}"}]},
            {"link_patterns": [{"pattern": "ok", "url": "https://x.example:{match}/t"}]},
            # Whitespace in the authority: Python's urlsplit tolerates it but
            # the browser's URL parser refuses it, so the rule would store
            # fine and silently never linkify.
            {"link_patterns": [{"pattern": "ok", "url": "https://exa mple.com/{match}"}]},
        ]
        async with TestClient(TestServer(config_client_app)) as client:
            for body in bad_bodies:
                resp = await client.put("/api/dashboard/config", json=body)
                assert resp.status == 400, body
                assert (await resp.json())["code"] == "invalid_link_patterns"
            # A malformed save persisted nothing.
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["link_patterns"] == []

    @pytest.mark.asyncio
    async def test_boolean_fields_reject_non_booleans(self, config_client_app):
        bool_fields = [
            "restore_sessions",
            "merge_queued_messages",
            "tail_fork_enabled",
            "fork_inherits_pin",
            "folder_suggestions_enabled",
            "folder_suggestions_auto_apply",
            "project_tags_enabled",
            "topic_tags_enabled",
            "link_previews",
            "quick_send",
            "session_grid",
            "mcp_app_panel",
            "side_panel_always_open",
            "side_panel_pin_summary",
            "show_bot_sessions_in_list",
            "new_chat_crew_mode",
            "auto_open_conductor_board",
        ]
        async with TestClient(TestServer(config_client_app)) as client:
            for field in bool_fields:
                resp = await client.put("/api/dashboard/config", json={field: "yes"})
                assert resp.status == 400, field
                assert field in (await resp.json())["error"], field

    @pytest.mark.asyncio
    async def test_coded_boolean_errors_carry_a_machine_code(self, config_client_app):
        coded = {
            "folder_suggestions_enabled": "invalid_folder_suggestions_enabled",
            "folder_suggestions_auto_apply": "invalid_folder_suggestions_auto_apply",
            "project_tags_enabled": "invalid_project_tags_enabled",
            "topic_tags_enabled": "invalid_topic_tags_enabled",
            "link_previews": "invalid_link_previews",
            "mcp_app_panel": "invalid_mcp_app_panel",
            "side_panel_always_open": "invalid_side_panel_always_open",
            "side_panel_pin_summary": "invalid_side_panel_pin_summary",
            "show_bot_sessions_in_list": "invalid_show_bot_sessions_in_list",
            "new_chat_crew_mode": "invalid_new_chat_crew_mode",
            "auto_open_conductor_board": "invalid_auto_open_conductor_board",
        }
        async with TestClient(TestServer(config_client_app)) as client:
            for field, code in coded.items():
                resp = await client.put("/api/dashboard/config", json={field: 1})
                assert (await resp.json())["code"] == code, field

    @pytest.mark.asyncio
    async def test_default_approval_mode_takes_a_start_mode_only(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            for bad in ("yolo", "trust_all", "", 1, None):
                resp = await client.put(
                    "/api/dashboard/config", json={"default_approval_mode": bad}
                )
                assert resp.status == 400, bad
                assert (await resp.json())["code"] == "invalid_default_approval_mode", bad
            got = await (await client.get("/api/dashboard/config")).json()
            assert got["default_approval_mode"] == "off"
            resp = await client.put("/api/dashboard/config", json={"default_approval_mode": "off"})
            assert resp.status == 200  # All chats off is a stored value

    @pytest.mark.asyncio
    async def test_restore_window_minutes_is_clamped(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config", json={"restore_window_minutes": 99_999}
            )
            assert resp.status == 200
            assert (await (await client.get("/api/dashboard/config")).json())[
                "restore_window_minutes"
            ] == 1440

            resp = await client.put(
                "/api/dashboard/config", json={"restore_window_minutes": -5}
            )
            assert resp.status == 200
            assert (await (await client.get("/api/dashboard/config")).json())[
                "restore_window_minutes"
            ] == 0

    @pytest.mark.asyncio
    async def test_restore_window_minutes_rejects_non_integer(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config", json={"restore_window_minutes": "soon"}
            )
            assert resp.status == 400
            assert "must be an integer" in (await resp.json())["error"]

    @pytest.mark.parametrize("raw", ["1e999", "-1e999"])
    @pytest.mark.asyncio
    async def test_restore_window_minutes_rejects_infinite(self, config_client_app, raw):
        """JSON reads ``1e999`` as an infinite float: the same 400, never a 500."""
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put(
                "/api/dashboard/config",
                data=f'{{"restore_window_minutes": {raw}}}',
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert "must be an integer" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_enum_fields_reject_unknown_values(self, config_client_app):
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"widget_density": "medium"})
            assert resp.status == 400
            assert "widget_density" in (await resp.json())["error"]

            resp = await client.put("/api/dashboard/config", json={"verbosity": "loud"})
            assert resp.status == 400
            assert "verbosity" in (await resp.json())["error"]

            resp = await client.put(
                "/api/dashboard/config", json={"default_memory_mode": "forgetful"}
            )
            assert resp.status == 400
            body = await resp.json()
            assert "default_memory_mode" in body["error"]
            assert body["code"] == "invalid_default_memory_mode"

    @pytest.mark.asyncio
    async def test_full_valid_put_round_trips_through_get(self, config_client_app):
        payload = {
            "restore_sessions": True,
            "restore_window_minutes": 30,
            "merge_queued_messages": True,
            "default_memory_mode": "temporary",
            "default_approval_mode": "trust",
            "widget_density": "less",
            "verbosity": "answer_only",
            "quick_send": True,
            "session_grid": True,
            "mcp_app_panel": True,
            "tail_fork_enabled": True,
            "fork_inherits_pin": False,
            "link_previews": True,
            "folder_suggestions_enabled": True,
            "folder_suggestions_auto_apply": True,
            "project_tags_enabled": False,
            "topic_tags_enabled": True,
            "side_panel_always_open": True,
            "side_panel_pin_summary": True,
            "show_bot_sessions_in_list": True,
            "new_chat_crew_mode": True,
            "auto_open_conductor_board": False,
        }
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json=payload)
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        for key, want in payload.items():
            assert got[key] == want, key

    @pytest.mark.asyncio
    async def test_cancellation_mid_load_is_still_audited(self, mock_sel):
        """A client disconnect while the config load is off-loop must not leave
        the authorized access absent from the SEL chain."""
        for method, tool in (("PUT", "dashboard_config_write"),
                             ("GET", "dashboard_config_read")):
            mock_sel.reset_mock()
            req = MagicMock()
            req.method = method
            # PUT is owner-gated ahead of the load. This test is about what the
            # LOAD does when it is cancelled, so the caller is the owner here;
            # the gate's own behaviour is covered by
            # TestDashboardConfigPutOwnerGate. Without this the MagicMock request
            # reads as a non-owner and the gate answers before the load runs.
            with patch(
                "kiro_crew.dashboard.handlers.source_providers."
                "is_owner_dashboard_request",
                return_value=True,
            ):
                with patch("asyncio.to_thread", side_effect=asyncio.CancelledError):
                    with pytest.raises(asyncio.CancelledError):
                        await files_mod.api_dashboard_config(req)
            mock_sel.log_tool_invocation.assert_called_once_with(
                session_key="dashboard",
                tool_name=tool,
                outcome="failure",
                error="request_cancelled",
            )


# ── pure helpers ──


class TestContentMatchesExt:
    def test_zip_container_requires_pk_signature(self):
        assert files_mod._content_matches_ext(".docx", b"PK\x03\x04rest")
        assert files_mod._content_matches_ext(".zip", b"PK\x05\x06")
        assert files_mod._content_matches_ext(".odt", b"PK\x07\x08")
        assert not files_mod._content_matches_ext(".xlsx", b"<html>nope</html>")

    def test_webp_needs_the_compound_riff_signature(self):
        assert files_mod._content_matches_ext(".webp", b"RIFF\x00\x00\x00\x00WEBPmore")
        assert not files_mod._content_matches_ext(".webp", b"RIFF\x00\x00\x00\x00WAVEmore")

    def test_known_prefixes_are_enforced(self):
        assert files_mod._content_matches_ext(".png", b"\x89PNG\r\n\x1a\n")
        assert not files_mod._content_matches_ext(".png", b"\xff\xd8\xffnot a png")
        assert files_mod._content_matches_ext(".gif", b"GIF89a")
        assert files_mod._content_matches_ext(".pdf", b"%PDF-1.4")
        assert files_mod._content_matches_ext(".gz", b"\x1f\x8b\x08")

    def test_raster_accept_set_is_unchanged_by_the_shared_sniffer(self):
        # Snapshot of the accept-set from before the shared-sniffer migration:
        # every raster extension still accepts its own true signature.
        accepted = {
            ".png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 8,
            ".jpg": b"\xff\xd8\xff\xe0" + b"\x00" * 12,
            ".jpeg": b"\xff\xd8\xff\xe1" + b"\x00" * 12,
            ".gif": b"GIF87a" + b"\x00" * 10,
            ".bmp": b"BM" + b"\x00" * 14,
            ".webp": b"RIFF\x10\x00\x00\x00WEBPVP8 ",
        }
        for ext, payload in accepted.items():
            assert files_mod._content_matches_ext(ext, payload), ext

    def test_a_riff_wave_payload_is_rejected_for_every_raster_ext(self):
        # A RIFF/WAVE audio file shares WebP's RIFF prefix; the shared sniffer
        # checks the form tag at offset 8, so it is not an image of any kind.
        wave = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 8
        for ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"):
            assert not files_mod._content_matches_ext(ext, wave), ext

    def test_unsignable_extensions_pass_through(self):
        # No reliable magic for text or SVG: the extension allowlist is the gate.
        assert files_mod._content_matches_ext(".md", b"# anything")
        assert files_mod._content_matches_ext(".svg", b"<svg/>")


class TestResolveRasterExt:
    WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8
    MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 8

    def test_truthful_name_is_kept_verbatim(self):
        # ".jpeg" stays ".jpeg" -- not normalised to the canonical ".jpg".
        assert files_mod._resolve_raster_ext(".jpeg", b"\xff\xd8\xff\xe1" + b"\x00" * 12) == ".jpeg"
        assert files_mod._resolve_raster_ext(".png", self.PNG) == ".png"

    def test_mislabelled_raster_maps_to_the_sniffed_types_extension(self):
        assert files_mod._resolve_raster_ext(".jpeg", self.WEBP) == ".webp"
        assert files_mod._resolve_raster_ext(".jpg", self.PNG) == ".png"
        assert files_mod._resolve_raster_ext(".png", b"GIF89a" + b"\x00" * 10) == ".gif"

    def test_non_raster_bytes_resolve_to_nothing(self):
        assert files_mod._resolve_raster_ext(".jpeg", self.HEIC) is None
        assert files_mod._resolve_raster_ext(".png", b"<html>") is None
        assert files_mod._resolve_raster_ext(".webp", b"RIFF\x00\x00\x00\x00WAVEmore") is None

    def test_non_raster_extension_is_not_this_helpers_business(self):
        assert files_mod._resolve_raster_ext(".pdf", b"%PDF-1.4") is None
        assert files_mod._resolve_raster_ext(".svg", self.PNG) is None

    def test_every_sniffable_raster_has_a_canonical_extension(self):
        from kiro_crew.messaging import raster

        assert set(files_mod._RASTER_MIME_EXT) == set(raster._MAGIC)
        assert set(files_mod._RASTER_MIME_EXT.values()) <= set(files_mod._RASTER_EXT_MIME)

    def test_mismatch_message_names_heif_containers(self):
        msg = files_mod._content_mismatch_message(".jpeg", self.HEIC)
        assert msg.startswith("This .jpeg file is really a HEIC/AVIF photo")
        assert ".webp" in msg

    def test_mismatch_message_for_other_bmff_brands_stays_generic(self):
        # An mp4 wearing .jpeg is not a photo container; do not call it one.
        msg = files_mod._content_mismatch_message(".jpeg", self.MP4)
        assert msg.startswith("This file is not really a .jpeg image")

    def test_mismatch_message_for_non_raster_extensions_is_unchanged(self):
        assert (
            files_mod._content_mismatch_message(".docx", b"nope")
            == "File content does not match its type: .docx"
        )


class TestFuzzyScore:
    def test_exact_and_stem_matches_outrank_everything(self):
        exact = files_mod._fuzzy_score("readme.md", "readme.md", "docs/readme.md")
        stem = files_mod._fuzzy_score("readme", "readme.md", "docs/readme.md")
        prefix = files_mod._fuzzy_score("read", "readme.md", "docs/readme.md")
        infix = files_mod._fuzzy_score("adme", "readme.md", "docs/readme.md")
        assert exact > prefix > infix
        assert stem > prefix

    def test_path_only_match_scores_below_name_match(self):
        in_path = files_mod._fuzzy_score("docs", "readme.md", "docs/readme.md")
        in_name = files_mod._fuzzy_score("adme", "readme.md", "docs/readme.md")
        assert 0 < in_path < in_name

    def test_subsequence_match_on_filename(self):
        # 'rdm' appears in order inside 'readme.md' but is not a substring.
        assert files_mod._fuzzy_score("rdm", "readme.md", "readme.md") > 0

    def test_subsequence_falls_back_to_the_relative_path(self):
        # 'dcsx' is not a subsequence of the filename, but is one of the path.
        assert files_mod._fuzzy_score("dcsx", "readme.md", "docs/extra/readme.md") > 0

    def test_unmatched_query_scores_zero(self):
        assert files_mod._fuzzy_score("zzqq", "readme.md", "docs/readme.md") == 0.0

    def test_shorter_names_get_the_brevity_bonus(self):
        short = files_mod._fuzzy_score("log", "log.txt", "log.txt")
        long = files_mod._fuzzy_score("log", "log_with_a_very_long_name.txt",
                                      "log_with_a_very_long_name.txt")
        assert short > long
