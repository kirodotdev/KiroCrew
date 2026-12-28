"""Pins the name-too-long refusal on ``GET/PUT/DELETE /api/skills/{name}``.

The URL name reaches the loader unbounded, and the loader's first ``exists()`` /
``is_dir()`` on ``<root>/<name>`` raises when the filesystem refuses the path for
its length. That escaped the handler as an uncoded 500. The handler maps the
filesystem's own too-long refusal onto the coded 400 ``POST /api/skills`` already
answers. A PUT whose skill folder refuses writes gets an actionable coded 503;
other ``OSError`` values keep their prior handling.
"""

from __future__ import annotations

import errno
import json
import os
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import kiro_crew.dashboard.handlers.prompts as prompts_mod
from kiro_crew import platform_compat
from kiro_crew.skills import SkillsLoader


@pytest.fixture(autouse=True)
def _owner(_floor_monkeypatch):
    """Run as the dashboard owner; the owner gate is covered in test_skill_write_guard.py."""
    _floor_monkeypatch.setattr(
        prompts_mod, "is_owner_dashboard_request", lambda _request: True, raising=False
    )


@pytest.fixture
def sel(monkeypatch) -> MagicMock:
    m = MagicMock()
    monkeypatch.setattr(prompts_mod, "_sel", lambda: m)
    return m


class _FakeRequest:
    """The slice of ``web.Request`` the detail handler reads for these verbs."""

    def __init__(self, method: str, name: str, body: dict | None = None) -> None:
        self.method = method
        self.match_info = {"name": name}
        self.app = {"state": SimpleNamespace(context_builder=None)}
        self.headers: dict = {}
        self.cookies: dict = {}
        self.query: dict = {}
        self._body = body or {}

    async def json(self) -> dict:
        return self._body


class _RaisingSkills:
    """A loader whose every verb raises *exc*, standing in for the filesystem."""

    _dir = "/skills"

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def load_skill(self, name: str, **_kw) -> str | None:
        raise self.exc

    def update_skill(self, name: str, content: str) -> bool:
        raise self.exc

    def delete_skill(self, name: str) -> bool:
        raise self.exc


def _use(monkeypatch, skills) -> None:
    monkeypatch.setattr(prompts_mod, "_get_skills", lambda _state: skills)


async def _call(method: str, name: str):
    body = {"content": "body"} if method == "PUT" else None
    return await prompts_mod.api_skill_detail(_FakeRequest(method, name, body))


async def _put_without_write_error(name: str = "my-skill"):
    """Call PUT, failing as an assertion when a filesystem error escapes."""
    try:
        return await _call("PUT", name)
    except OSError as exc:
        pytest.fail(f"skill save error escaped: {exc!r}")


def _is_name_too_long(resp) -> bool:
    return resp.status == 400 and json.loads(resp.body)["code"] == "name_too_long"


VERBS = ("GET", "PUT", "DELETE")


class TestMappedRefusal:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", VERBS)
    async def test_enametoolong_is_a_coded_400(self, monkeypatch, sel, method):
        _use(monkeypatch, _RaisingSkills(OSError(errno.ENAMETOOLONG, "File name too long")))
        assert _is_name_too_long(await _call(method, "a" * 300))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", VERBS)
    async def test_windows_path_too_long_is_a_coded_400(self, monkeypatch, sel, method):
        # CPython files a Windows too-long path under ENOENT; only winerror says so.
        exc = OSError(errno.ENOENT, "winerror 206")
        exc.winerror = 206  # type: ignore[attr-defined]
        _use(monkeypatch, _RaisingSkills(exc))
        assert _is_name_too_long(await _call(method, "a" * 300))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ("PUT", "DELETE"))
    async def test_a_refused_mutation_is_audited(self, monkeypatch, sel, method):
        _use(monkeypatch, _RaisingSkills(OSError(errno.ENAMETOOLONG, "File name too long")))
        await _call(method, "a" * 300)
        kwargs = sel.log_tool_invocation.call_args.kwargs
        assert kwargs["outcome"] == "rejected"
        assert kwargs["metadata"]["reason"] == "name_too_long"
        assert kwargs["tool_name"] == (
            "api_skill_update" if method == "PUT" else "api_skill_delete"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc",
        (
            PermissionError(errno.EACCES, "denied"),
            PermissionError(errno.EPERM, "not permitted"),
            OSError(errno.EROFS, "read-only filesystem"),
        ),
    )
    async def test_a_put_to_an_unwritable_skill_folder_is_actionable(self, monkeypatch, sel, exc):
        _use(monkeypatch, _RaisingSkills(exc))

        response = await _put_without_write_error()

        expected_folder = os.path.join("/skills", "my-skill")
        assert response.status == 503
        assert json.loads(response.body) == {
            "error": f"Make '{expected_folder}' writable, then press Save again.",
            "code": "skill_write_failed",
        }
        kwargs = sel.log_tool_invocation.call_args.kwargs
        assert kwargs["outcome"] == "error"
        assert kwargs["metadata"] == {"name": "my-skill", "reason": "folder_not_writable"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ("GET", "DELETE"))
    async def test_a_permission_error_on_other_verbs_still_raises(self, monkeypatch, sel, method):
        _use(monkeypatch, _RaisingSkills(PermissionError(errno.EACCES, "denied")))
        with pytest.raises(PermissionError):
            await _call(method, "my-skill")

    @pytest.mark.asyncio
    async def test_a_permission_error_while_reading_the_edit_base_still_raises(
        self, monkeypatch, sel
    ):
        _use(monkeypatch, _RaisingSkills(PermissionError(errno.EACCES, "denied")))
        request = _FakeRequest("PUT", "my-skill", {"content": "body", "base_hash": "0" * 64})

        with pytest.raises(PermissionError):
            await prompts_mod.api_skill_detail(request)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("winerror", (32, 33))
    async def test_a_windows_sharing_violation_still_raises(self, monkeypatch, sel, winerror):
        exc = PermissionError(errno.EACCES, "file in use")
        exc.winerror = winerror  # type: ignore[attr-defined]
        _use(monkeypatch, _RaisingSkills(exc))
        with pytest.raises(PermissionError):
            await _call("PUT", "my-skill")

    @pytest.mark.asyncio
    async def test_windows_access_denied_checks_for_a_held_file(self, monkeypatch, sel):
        exc = PermissionError(errno.EACCES, "access denied")
        exc.winerror = 5  # type: ignore[attr-defined]
        _use(monkeypatch, _RaisingSkills(exc))
        loop_thread = threading.get_ident()
        checked: list[tuple[str, int]] = []

        def held_open_elsewhere(path) -> bool:
            checked.append((os.fspath(path), threading.get_ident()))
            return True

        monkeypatch.setattr(platform_compat, "file_held_open_elsewhere", held_open_elsewhere)

        with pytest.raises(PermissionError):
            await _call("PUT", "my-skill")

        assert [path for path, _thread_id in checked] == [
            os.path.join("/skills", "my-skill", "SKILL.md")
        ]
        assert all(thread_id != loop_thread for _path, thread_id in checked)

    @pytest.mark.asyncio
    async def test_windows_access_denied_without_a_hold_is_actionable(self, monkeypatch, sel):
        exc = PermissionError(errno.EACCES, "access denied")
        exc.winerror = 5  # type: ignore[attr-defined]
        _use(monkeypatch, _RaisingSkills(exc))
        monkeypatch.setattr(platform_compat, "file_held_open_elsewhere", lambda _path: False)

        response = await _put_without_write_error()

        assert response.status == 503
        assert json.loads(response.body)["code"] == "skill_write_failed"


@pytest.mark.skipif(
    sys.platform == "win32", reason="the 300-byte component is the POSIX ENAMETOOLONG arm"
)
class TestRealLoader:
    """The reported case, end to end over a real ``SkillsLoader``."""

    @pytest.fixture
    def loader(self, tmp_path, monkeypatch) -> SkillsLoader:
        # The root must exist, as it does on a real install: with no root the
        # kernel stops at the missing parent (ENOENT) and never judges the
        # over-long component, so the probe answers "absent" instead of raising.
        (tmp_path / "skills").mkdir()
        skills = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
        _use(monkeypatch, skills)
        return skills

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", VERBS)
    async def test_a_300_character_name_is_a_400_or_a_404_by_the_probe(
        self, loader, sel, method, tmp_path
    ):
        """The coded 400 where the existence probe raises (CPython 3.12 and 3.13); from
        3.14 the probe answers "absent" and the name is a 404, never a 500."""
        name = "a" * 300
        try:
            (tmp_path / "skills" / name).exists()
        except OSError:
            assert _is_name_too_long(await _call(method, name))
        else:
            assert (await _call(method, name)).status == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", VERBS)
    async def test_a_missing_ordinary_name_is_still_404(self, loader, sel, method):
        assert (await _call(method, "no-such-skill")).status == 404
