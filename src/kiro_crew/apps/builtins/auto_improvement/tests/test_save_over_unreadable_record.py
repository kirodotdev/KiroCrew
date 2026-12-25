"""A save over a damaged or unreadable record must not rebuild it from an empty base.

``PUT /config``, repository setup and the session save used ``store.read_json``,
which answers the default for a file that does not parse or cannot be opened, as
the base of a full rewrite. These tests drive the handlers directly with the
fixtures and helpers of ``test_ai_backend_routes_coverage``.
"""

from __future__ import annotations

import os
from typing import Any
from unittest import mock

import pytest

from ..backend import clone_setup, routes, store
from .test_ai_backend_routes_coverage import (  # noqa: F401 -- autouse fixtures
    _json_of,
    _request,
    _unreadable,
    _write,
    data_root,
    recipe,
    registry,
    supervisor,
)

URL = "https://github.com/owner/repo"


def _stub_clone(monkeypatch: pytest.MonkeyPatch) -> None:
    result = {
        "clone": "/scratch/repo",
        "display": "owner/repo",
        "origin_url": "https://github.com/owner/repo.git",
        "push_disabled": True,
        "target_url": URL,
    }
    monkeypatch.setattr(clone_setup, "setup_safe_clone", lambda *_a, **_k: (dict(result), ""))


@pytest.mark.asyncio
class TestPutConfig:
    @pytest.mark.parametrize("damaged", ['{"clone": "/keep/me"}\n}', "[1, 2]", "\xff\xfe"])
    async def test_a_damaged_config_is_left_unchanged(self, damaged: str) -> None:
        path = store.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(damaged.encode("latin-1"))
        before = path.read_bytes()
        response = await routes._handle_put_config(_request("PUT", body={"measureReps": 7}))
        assert response.status == 500
        assert _json_of(response)["code"] == "config_unreadable"
        assert path.read_bytes() == before

    async def test_an_unopenable_config_is_left_unchanged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = store.config_path()
        _write(path, '{"clone": "/keep/me"}')
        with monkeypatch.context() as scoped:
            _unreadable(scoped, ".json")
            response = await routes._handle_put_config(_request("PUT", body={"measureReps": 7}))
        assert response.status == 500
        assert path.read_text(encoding="utf-8") == '{"clone": "/keep/me"}'


@pytest.mark.asyncio
class TestSetup:
    async def test_a_damaged_config_is_kept_aside(self, monkeypatch: pytest.MonkeyPatch) -> None:
        path = store.config_path()
        damaged = b'{"measureReps": 7}\r\n}'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(damaged)
        _stub_clone(monkeypatch)
        response = await routes._handle_setup_clone(_request("POST", body={"url": URL}))
        assert response.status == 200
        assert path.with_name("config.json.unreadable").read_bytes() == damaged
        assert store.read_json(path, {})["clone"] == "/scratch/repo"

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    async def test_a_planted_destination_symlink_is_never_followed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = store.config_path()
        _write(path, "{")
        victim = store.data_dir() / "victim.json"
        _write(victim, "keep")
        try:
            path.with_name("config.json.unreadable").symlink_to(victim)
        except OSError:
            pytest.skip("symlinks not permitted")
        _stub_clone(monkeypatch)
        response = await routes._handle_setup_clone(_request("POST", body={"url": URL}))
        assert response.status == 200
        assert victim.read_text(encoding="utf-8") == "keep"
        assert path.with_name("config.json.unreadable.1").read_text(encoding="utf-8") == "{"

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    async def test_a_symlinked_source_is_refused_not_copied(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = store.data_dir() / "secret.env"
        _write(secret, "TOKEN=abc")
        path = store.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(secret)
        except OSError:
            pytest.skip("symlinks not permitted")
        _stub_clone(monkeypatch)
        response = await routes._handle_setup_clone(_request("POST", body={"url": URL}))
        assert response.status == 500
        assert not list(path.parent.glob("*.unreadable*"))

    async def test_a_failed_copy_refuses_and_writes_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = store.config_path()
        _write(path, "{")
        _stub_clone(monkeypatch)
        monkeypatch.setattr(store, "keep_unreadable_copy", mock.Mock(side_effect=OSError("disk")))
        response = await routes._handle_setup_clone(_request("POST", body={"url": URL}))
        assert response.status == 500
        assert _json_of(response)["code"] == "config_unreadable"
        assert path.read_text(encoding="utf-8") == "{"


@pytest.mark.asyncio
class TestSaveSession:
    KEY = "pr-o_r-1"

    def _save(self, **body: Any) -> Any:
        return routes._handle_save_session(_request("PUT", match_info={"key": self.KEY}, body=body))

    async def test_a_damaged_record_is_kept_aside(self) -> None:
        store.save_session(self.KEY, {"slot_key": "s", "title": "t"})
        path = store.session_path(self.KEY)
        damaged = path.read_bytes() + b"\r\n}"
        path.write_bytes(damaged)
        response = await self._save(status="open")
        assert response.status == 200
        assert _json_of(response)["session"]["status"] == "open"
        assert path.with_name(path.name + ".unreadable").read_bytes() == damaged

    async def test_an_unopenable_record_is_left_unchanged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store.save_session(self.KEY, {"slot_key": "s"})
        path = store.session_path(self.KEY)
        before = path.read_bytes()
        with monkeypatch.context() as scoped:
            _unreadable(scoped, ".json")
            response = await self._save(status="open")
        assert response.status == 500
        assert _json_of(response)["code"] == "session_unreadable"
        assert path.read_bytes() == before
