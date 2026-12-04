"""Unit tests for chat_voice.py — voice config and synthesis endpoints."""

from __future__ import annotations

import asyncio
import builtins
import json
import textwrap
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until


def _make_voice_app(state):
    from kiro_crew.dashboard.chat_voice import (
        api_voice_cancel,
        api_voice_config,
        api_voice_synthesize,
        register_voice_lifecycle,
    )

    app = web.Application()
    app["state"] = state
    register_voice_lifecycle(app)
    app.router.add_get("/api/voice/config", api_voice_config)
    app.router.add_put("/api/voice/config", api_voice_config)
    app.router.add_post("/api/voice/synthesize", api_voice_synthesize)
    app.router.add_post("/api/voice/cancel", api_voice_cancel)
    return app


class TestVoiceConfig:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("body", "expect_code"),
        [
            (["system_voice"], True),
            (["engine"], True),
            ("system_voice", True),
            (42, True),
            (None, False),
        ],
        ids=["list-with-key", "list-with-legacy-key", "bare-string", "number", "null"],
    )
    async def test_non_object_body_is_rejected_not_a_500(
        self, tmp_path, monkeypatch, body, expect_code
    ):
        """A JSON body that is not an object must be a 400, never a crash.

        ``"system_voice" in body`` also passes for ``["system_voice"]``, and the subscript
        then raises TypeError. The guard is ``read_bounded_json`` (``body_not_object``);
        ``None`` fails in the parse branch as ``invalid_json`` and is asserted apart.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json=body)
            assert resp.status == 400, f"{body!r} produced {resp.status}"
            if expect_code:
                assert (await resp.json())["code"] == "body_not_object"

    @pytest.mark.parametrize(
        "field",
        [
            "voice",
            "system_voice",
            "aws_profile",
            "region",
        ],
    )
    @pytest.mark.parametrize("bad", [{}, [], 3, True])
    @pytest.mark.asyncio
    async def test_non_string_config_field_is_rejected_not_stringified(
        self, tmp_path, monkeypatch, field, bad
    ):
        """A wrong-typed string field must 400, never persist ``str(value)``.

        ``str({})`` is ``"{}"``, a voice name no engine can satisfy, so synthesis goes
        silent. Coercing to ``""`` is wrong too: an empty ``system_voice`` means the OS
        default. ``rate``/``pitch`` are absent because they degrade to a default by contract;
        ``True`` is in because a naive ``isinstance(v, (str, int))`` guard lets it through.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={field: bad})
            assert resp.status == 400, f"{field}={bad!r} produced {resp.status}"
            payload = await resp.json()
            assert payload["code"] == "field_not_string"
            assert field in payload["error"]
        # Nothing was persisted: a rejected write must not leave the garbage behind.
        cfg = tmp_path / "config.json"
        if cfg.exists():
            assert "{}" not in cfg.read_text()

    @pytest.mark.parametrize("field", ["enabled", "autoSpeak", "autoSpeakAfterDictation"])
    @pytest.mark.parametrize("bad", ["false", "true", 0, 1, {}, []])
    @pytest.mark.asyncio
    async def test_non_boolean_flag_is_rejected_not_coerced(
        self, tmp_path, monkeypatch, field, bad
    ):
        """A wrong-typed flag must 400 rather than pass through ``bool()``.

        ``bool("false")`` is ``True``, so ``"false"`` would ENABLE voice. ``0``/``1`` are
        not booleans either.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={field: bad})
            assert resp.status == 400, f"{field}={bad!r} produced {resp.status}"
            assert (await resp.json())["code"] == "field_not_boolean"

    @pytest.mark.asyncio
    async def test_a_rejected_patch_applies_none_of_its_fields(self, tmp_path, monkeypatch):
        """A 400 must leave `_vc` untouched, including fields validated earlier.

        `PUT {"provider": "polly", "system_voice": {}}` has a valid provider, checked
        FIRST, and a bad voice. Applying fields while walking them would switch the
        provider and still answer 400.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        from kiro_crew.dashboard import chat_voice as cv

        before = cv._vc.provider
        other = next(p for p in ("polly", "system") if p != before)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put(
                "/api/voice/config", json={"provider": other, "system_voice": {}}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "field_not_string"
        assert cv._vc.provider == before, "a refused PUT changed the live provider"

    @pytest.mark.asyncio
    async def test_get_config(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=True,
            auto_speak=False,
            auto_speak_after_dictation=False,
            speak_mode="full",
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="us-east-1",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.get("/api/voice/config")
            assert resp.status == 200
            data = await resp.json()
            assert data["voice"] == "Joanna"
            assert data["engine"] == "neural"
            assert data["enabled"] is True
            # autoSpeak reflects the dedicated auto_speak field, not `enabled` —
            # they're independent toggles in the Settings UI.
            assert data["autoSpeak"] is False

    @pytest.mark.asyncio
    async def test_get_config_auto_speak_independent_of_enabled(self, tmp_path, monkeypatch):
        # `autoSpeak` must not alias `global_enabled`: if it did, a user
        # with voice enabled but auto-speak off would still get auto-spoken
        # replies (and vice versa). The two must be reported independently.
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=True,
            auto_speak=False,
            auto_speak_after_dictation=False,
            speak_mode="full",
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.get("/api/voice/config")
            data = await resp.json()
            assert data["enabled"] is True
            assert data["autoSpeak"] is False

    @pytest.mark.asyncio
    async def test_put_config_updates_voice(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        # Write a config file so PUT can persist
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"voice": "Matthew", "enabled": True})
            assert resp.status == 200
            assert mock_vc.default_voice == "Matthew"
            assert mock_vc.global_enabled is True

    @pytest.mark.asyncio
    async def test_put_config_updates_auto_speak_independently_of_enabled(
        self, tmp_path, monkeypatch
    ):
        # PUT {"autoSpeak": ...} must not flip `global_enabled`
        # (the primary voice switch) instead of the dedicated `auto_speak` field —
        # otherwise unchecking "Auto-speak responses" in Settings silently disables
        # voice entirely, including the manual speak button.
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=True,
            auto_speak=True,
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"autoSpeak": False})
            assert resp.status == 200
            assert mock_vc.auto_speak is False
            # Turning auto-speak off must NOT also disable voice globally.
            assert mock_vc.global_enabled is True
        persisted = json.loads(cfg_path.read_text(encoding="utf-8"))["voice_reply"]
        assert persisted["auto_speak"] is False

    @pytest.mark.asyncio
    async def test_get_config_exposes_provider_without_piper_keys(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=True,
            auto_speak=False,
            auto_speak_after_dictation=False,
            speak_mode="full",
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.get("/api/voice/config")
            assert resp.status == 200
            data = await resp.json()
            assert data["provider"] == "system"
            assert not [key for key in data if key.startswith("piper")]

    @pytest.mark.asyncio
    async def test_put_config_ignores_the_removed_piper_provider(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put(
                "/api/voice/config",
                json={
                    "provider": "piper",
                    "piper_model": " ~/voices/en.onnx ",
                    "piper_length_scale": 1.5,
                },
            )
            assert resp.status == 200
            assert mock_vc.provider == "polly"  # unchanged: piper is not selectable
        # Nothing this request named is a managed key any more, so nothing is written.
        assert json.loads(cfg_path.read_text(encoding="utf-8")) == {}

    @pytest.mark.asyncio
    async def test_put_config_rejects_invalid_provider(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"provider": "bogus"})
            assert resp.status == 200
            # Invalid provider ignored — unchanged
            assert mock_vc.provider == "system"
            # ...and named, so the caller does not read the 200 as saved.
            body = await resp.json()
            assert body["ok"] is True
            assert [w["code"] for w in body["warnings"]] == ["voice_provider_unknown"]
            assert body["warnings"][0]["field"] == "provider"

    @pytest.mark.asyncio
    async def test_put_config_unhashable_engine_does_not_500(self, tmp_path, monkeypatch):
        # `body["engine"] in VALID_ENGINES` (a frozenset) raises
        # TypeError: unhashable type on a JSON list/dict value, 500ing the PUT.
        # The provider check above was already guarded; engine was missed.
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            for bad in ({"engine": ["neural"]}, {"engine": {"x": 1}}, {"engine": "turbo"}):
                resp = await client.put("/api/voice/config", json=bad)
                assert resp.status == 200  # not a 500
                body = await resp.json()
                assert [w["code"] for w in body["warnings"]] == ["voice_engine_unknown"]
            # Unhashable/non-str engine ignored — unchanged
            assert mock_vc.default_engine == "generative"

    @pytest.mark.asyncio
    async def test_put_config_unhashable_provider_does_not_500(self, tmp_path, monkeypatch):
        # `body["provider"] in VALID_PROVIDERS` would raise TypeError on an
        # unhashable JSON value (list/dict); the isinstance(str) guard prevents it.
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"provider": ["polly"]})
            assert resp.status == 200
            assert mock_vc.provider == "system"  # unchanged, not crashed

    @pytest.mark.asyncio
    async def test_put_config_saves_the_rest_of_a_patch_beside_an_unknown_provider(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put(
                "/api/voice/config",
                json={"provider": "bogus", "engine": "neural", "voice": "Joanna"},
            )
            assert resp.status == 200
            body = await resp.json()
        assert [w["field"] for w in body["warnings"]] == ["provider"]
        assert mock_vc.provider == "system"
        assert mock_vc.default_engine == "neural"
        assert mock_vc.default_voice == "Joanna"
        saved = json.loads(cfg_path.read_text())["voice_reply"]
        assert "provider" not in saved

    @pytest.mark.asyncio
    async def test_put_config_with_only_known_values_carries_no_warnings(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=False,
            auto_speak=False,
            provider="system",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({}))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"engine": "neural"})
            assert resp.status == 200
            assert await resp.json() == {"ok": True}

    @pytest.mark.asyncio
    async def test_put_config_preserves_unmanaged_voice_reply_keys(self, tmp_path, monkeypatch):
        # The PUT persists a fixed key set but the loader also reads
        # auto_reply_to_voice from voice_reply — a wholesale rewrite would drop
        # it. Merge must preserve keys this handler doesn't manage.
        # (auto_speak IS managed by this handler — see
        # test_put_config_updates_auto_speak_independently_of_enabled — so it's
        # written from the live `_vc.auto_speak`, not merely carried over.)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            global_enabled=True,
            auto_speak=True,
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(
            json.dumps(
                {"voice_reply": {"enabled": True, "auto_reply_to_voice": False, "auto_speak": True}}
            )
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"voice": "Matthew"})
            assert resp.status == 200
        persisted = json.loads(cfg_path.read_text(encoding="utf-8"))["voice_reply"]
        assert persisted["voice_id"] == "Matthew"  # updated
        assert persisted["auto_reply_to_voice"] is False  # preserved (not dropped)
        assert persisted["auto_speak"] is True  # written from _vc.auto_speak

    @pytest.mark.asyncio
    async def test_put_config_invalid_json(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock()
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put(
                "/api/voice/config", data=b"not json", headers={"Content-Type": "application/json"}
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "raw",
        [
            b'{"timezone": "Asia/Shanghai", "voice_reply": {"voice_id": "Ruth"',
            b"",
        ],
        ids=["truncated", "empty"],
    )
    async def test_put_on_an_unreadable_config_is_refused_and_applies_nothing(
        self, tmp_path, monkeypatch, raw
    ):
        """A write that could not land is a 5xx, the file keeps its bytes, and the
        live `_vc` keeps its value: a swallowed failure behind {"ok": true} would
        run a setting the next restart silently reverts."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(default_voice="Ruth", global_enabled=False)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_bytes(raw)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: cfg_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"voice": "Matthew", "enabled": True})
            assert resp.status == 500
            assert (await resp.json())["code"] == "config_corrupt"
        assert cfg_path.read_bytes() == raw
        assert mock_vc.default_voice == "Ruth"
        assert mock_vc.global_enabled is False

    @pytest.mark.asyncio
    async def test_put_is_a_locked_delta_write_off_the_loop(self, tmp_path, monkeypatch):
        """The persist is ``update_config_locked`` (flock + tmp/rename + meta stamp
        + live-watcher wake) run in a worker, never an ``open(..., "w")``
        truncate-then-write -- the torn-read window the config spec names as the
        cause of "all my settings reset themselves". Only the named key changes;
        every other section and voice key keeps its value."""
        from kiro_crew.config import loader
        from kiro_crew.dashboard import chat_voice as cv

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(default_voice="Ruth")
        monkeypatch.setattr(cv, "_vc", mock_vc)
        cfg_path = tmp_path / "config.json"
        seeded = {
            "timezone": "Asia/Shanghai",
            "agent": {"approval_mode": "interactive"},
            "voice_reply": {"enabled": True, "rate": "120%", "auto_reply_to_voice": False},
        }
        cfg_path.write_text(json.dumps(seeded), encoding="utf-8")
        monkeypatch.setattr(cv, "config_path", lambda: cfg_path)

        seen: dict[str, object] = {}
        real = loader.update_config_locked

        def _spy(*args, **kwargs):
            seen["on_loop"] = _on_running_loop()
            seen["path"] = args[0] if args else kwargs.get("path")
            return real(*args, **kwargs)

        monkeypatch.setattr(cv, "update_config_locked", _spy)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.put("/api/voice/config", json={"voice": "Matthew"})
            assert resp.status == 200
        assert seen == {"on_loop": False, "path": cfg_path}
        persisted = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "meta" in persisted, "the locked writer stamps meta; a raw dump does not"
        persisted.pop("meta")
        expected = json.loads(json.dumps(seeded))
        expected["voice_reply"]["voice_id"] = "Matthew"
        assert persisted == expected
        assert mock_vc.default_voice == "Matthew"


def _on_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class TestVoiceSynthesize:
    @pytest.mark.asyncio
    async def test_synthesize_empty_text_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "", "slot": "s1"})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_synthesize_success(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            # Named explicitly: routing sends every non-Polly provider to the
            # single-file path, so leaving this to MagicMock's auto-attribute
            # would exercise the wrong branch from the one mocked below.
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        # Mock streaming_voice_reply to yield one chunk
        async def mock_stream(*a, **kw):
            yield 0, "Hello", b"\x00\x01\x02"

        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.streaming_voice_reply", mock_stream)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.stitch_mp3s", AsyncMock(return_value=None)
        )

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post(
                "/api/voice/synthesize", json={"text": "Hello world", "slot": "s1"}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["chunks"] == 1
        # The stitch failed, yet every chunk was sent: the request still
        # settles, with no replay clip.
        complete = [
            call.args[1]
            for call in state.broadcast_ws.call_args_list
            if call.args[0] == "voice_complete"
        ]
        assert len(complete) == 1
        assert complete[0]["chunks"] == 1
        assert complete[0]["request_id"] == data["request_id"]
        assert "audio" not in complete[0]

    @pytest.mark.asyncio
    async def test_the_polly_chunks_are_written_and_read_off_the_event_loop(
        self, tmp_path, monkeypatch
    ):
        """Same rule, streaming path — and it is the worse of the two.

        The chunk spill runs once per SENTENCE inside the streaming loop, so a
        long reply blocks the loop repeatedly, and the stitched mp3 is then read
        whole on top of that.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        async def _mock_stream(*a, **kw):
            yield 0, "Hello", b"\x00\x01\x02"
            yield 1, "Again", b"\x03\x04\x05"

        final = tmp_path / "final.mp3"
        final.write_bytes(b"ID3stitched-audio")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.streaming_voice_reply", _mock_stream)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.stitch_mp3s", AsyncMock(return_value=str(final))
        )

        loop_thread = threading.get_ident()
        audio_io_threads: list[int] = []
        real_open = builtins.open

        def _watch_open(file, *args, **kwargs):
            # Both the per-sentence chunk spill and the stitched read are `.mp3`;
            # the chunk path is chosen by mkstemp, so match on the suffix rather
            # than on a path the test cannot know in advance.
            if str(file).endswith(".mp3"):
                audio_io_threads.append(threading.get_ident())
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", _watch_open)

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post(
                "/api/voice/synthesize", json={"text": "Hello. Again.", "slot": "s1"}
            )
            assert resp.status == 200
            assert (await resp.json())["chunks"] == 2

        # Two chunk writes plus the stitched read: the probe must have seen all
        # three, otherwise "not on the loop" would be vacuously true.
        assert (
            len(audio_io_threads) == 3
        ), f"expected 2 chunk writes + 1 stitched read, saw {len(audio_io_threads)}"
        assert loop_thread not in audio_io_threads, (
            "synthesized audio was written or read on the gateway event loop "
            f"(thread {loop_thread})"
        )

    @pytest.mark.asyncio
    async def test_synthesize_exception_returns_502_and_broadcasts_error(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            # Named explicitly: routing sends every non-Polly provider to the
            # single-file path, so leaving this to MagicMock's auto-attribute
            # would exercise the wrong branch from the one mocked below.
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        # Mock streaming_voice_reply to raise an exception
        async def mock_stream_error(*a, **kw):
            raise RuntimeError("Polly synthesis failed")
            yield  # noqa: unreachable - makes this a generator

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.streaming_voice_reply", mock_stream_error
        )

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "Hello", "slot": "s1"})
            assert resp.status == 502
            data = await resp.json()
            assert data["ok"] is False
            assert "error" in data
        state.broadcast_ws.assert_called()
        call_args = state.broadcast_ws.call_args
        assert call_args[0][0] == "voice_error"
        assert call_args[0][1]["slot"] == "s1"

    @pytest.mark.asyncio
    async def test_polly_consent_refusal_reaches_the_client_with_its_code(
        self, tmp_path, monkeypatch
    ):
        """Profile repointed at another account: read aloud names the refusal.

        The real stream runs here, so this pins the whole path from the gate to
        the response code the dashboard maps to its notice. The gate withdraws
        the stale grant and logs the accounts; the client gets fixed text with
        neither account nor the profile name in it.
        """
        from kiro_crew import aws_consent
        from kiro_crew.config.loader import config_dir

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        config_dir().mkdir(parents=True, exist_ok=True)
        _consent_to_polly(profile="polly-reader", region="us-east-1")

        async def _repointed(_profile, _region, *, use_cache=True):
            return aws_consent.Identity(ok=True, account="999988887777")

        monkeypatch.setattr(aws_consent, "probe_identity", _repointed)
        mock_vc = MagicMock(
            provider="polly",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="+0%",
            aws_profile="polly-reader",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        spawn = AsyncMock(side_effect=AssertionError("the AWS CLI must not run"))
        monkeypatch.setattr("kiro_crew.voice_reply.create_subprocess_limited", spawn)

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post(
                "/api/voice/synthesize", json={"text": "First. Second.", "slot": "s1"}
            )
            assert resp.status == 502
            data = await resp.json()
        event, payload = state.broadcast_ws.call_args[0]
        assert event == "voice_error"
        assert payload["slot"] == "s1"
        fixed = (
            "Amazon Polly use is not confirmed for this profile and region. "
            "Nothing was sent to AWS. Confirm it in Settings -> Voice."
        )
        for carried in (data, payload):
            assert carried["code"] == "voice_consent_required"
            assert carried["error"] == fixed
            for secret in ("111122223333", "999988887777", "polly-reader"):
                assert secret not in carried["error"]
        spawn.assert_not_called()

    @pytest.mark.asyncio
    async def test_polly_aws_rejection_reaches_the_client_with_its_code(
        self, tmp_path, monkeypatch
    ):
        """Consent stands, but AWS rejects every sentence: name the cause once.

        The stream must fail at the first sentence with ``voice_polly_rejected`` (fixed
        text, no CLI stderr), not fall through to the generic "no audio" notice.
        """
        from kiro_crew import aws_consent
        from kiro_crew.config.loader import config_dir

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        config_dir().mkdir(parents=True, exist_ok=True)
        _consent_to_polly(profile="polly-reader", region="us-east-1")

        async def _granted(_profile, _region, *, use_cache=True):
            return aws_consent.Identity(ok=True, account="111122223333")

        monkeypatch.setattr(aws_consent, "probe_identity", _granted)
        # The AWS CLI must resolve so the argv is built and the spawn is reached;
        # the spawn itself returns a nonzero proc, so no real CLI runs.
        monkeypatch.setattr("kiro_crew.voice_reply.resolve_aws_bin", lambda: "aws")
        monkeypatch.setattr(
            "kiro_crew.voice_reply.shutil.which",
            lambda name, *a, **k: "/usr/bin/aws" if name == "aws" else None,
        )
        monkeypatch.setattr("kiro_crew.voice_reply.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.voice_reply.cgroup_scope_argv", lambda argv: list(argv))
        rejected_proc = AsyncMock()
        rejected_proc.communicate = AsyncMock(
            return_value=(
                b"",
                # The AWS CLI stderr reported for this failure.
                b"An error occurred (ValidationException) when calling the "
                b"SynthesizeSpeech operation: The selected engine is not supported "
                b"in this region",
            )
        )
        rejected_proc.returncode = 255
        rejected_proc.kill = MagicMock()
        rejected_proc.wait = AsyncMock()

        async def _spawn(*_argv, **_kw):
            return rejected_proc

        monkeypatch.setattr("kiro_crew.voice_reply.create_subprocess_limited", _spawn)
        mock_vc = MagicMock(
            provider="polly",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="+0%",
            aws_profile="polly-reader",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post(
                "/api/voice/synthesize", json={"text": "First. Second.", "slot": "s1"}
            )
            assert resp.status == 502
            data = await resp.json()
        event, payload = state.broadcast_ws.call_args[0]
        assert event == "voice_error"
        assert payload["slot"] == "s1"
        fixed = (
            "Amazon Polly does not offer the selected voice or engine in the "
            "selected AWS region. In the Text-to-speech settings, pick a different "
            "Voice, Engine, or Region."
        )
        for carried in (data, payload):
            assert carried["code"] == "voice_polly_rejected"
            assert carried["error"] == fixed
            assert "ValidationException" not in carried["error"]
            # The client's own engine is unaffected by the AWS region, so the
            # rejection carries the cleaned text a manual Read aloud speaks.
            assert carried["speakable"] == "First. Second."

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("aws_on_path", "code", "speakable"),
        [(True, "voice_synthesis_failed", None), (False, "voice_unavailable", "First. Second.")],
    )
    async def test_polly_no_audio_is_a_failure_unless_the_cli_is_missing(
        self, tmp_path, monkeypatch, aws_on_path, code, speakable
    ):
        """With the CLI present, AccessDenied on every sentence gets the notice.

        Only a host without the AWS CLI answers the client-fallback code, so
        an account fault is never masked by browser speech.
        """
        from kiro_crew import aws_consent
        from kiro_crew.config.loader import config_dir

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        config_dir().mkdir(parents=True, exist_ok=True)
        _consent_to_polly(profile="polly-reader", region="us-east-1")

        async def _granted(_profile, _region, *, use_cache=True):
            return aws_consent.Identity(ok=True, account="111122223333")

        monkeypatch.setattr(aws_consent, "probe_identity", _granted)
        monkeypatch.setattr("kiro_crew.voice_reply.resolve_aws_bin", lambda: "aws")
        monkeypatch.setattr(
            "kiro_crew.voice_reply.shutil.which",
            lambda name, *a, **k: "/usr/bin/aws" if aws_on_path and name == "aws" else None,
        )
        monkeypatch.setattr("kiro_crew.voice_reply.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.voice_reply.cgroup_scope_argv", lambda argv: list(argv))
        denied_proc = AsyncMock()
        denied_proc.communicate = AsyncMock(
            return_value=(
                b"",
                b"An error occurred (AccessDeniedException) when calling the "
                b"SynthesizeSpeech operation: not authorized to perform polly:SynthesizeSpeech",
            )
        )
        denied_proc.returncode = 255

        async def _spawn(*_argv, **_kw):
            return denied_proc

        monkeypatch.setattr("kiro_crew.voice_reply.create_subprocess_limited", _spawn)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice._vc",
            MagicMock(
                provider="polly",
                default_voice="Ruth",
                default_engine="generative",
                default_rate="100%",
                default_pitch="+0%",
                aws_profile="polly-reader",
                region="us-east-1",
            ),
        )

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post(
                "/api/voice/synthesize", json={"text": "First. Second.", "slot": "s1"}
            )
            assert resp.status == 502
            data = await resp.json()
        event, payload = state.broadcast_ws.call_args[0]
        assert event == "voice_error"
        assert (data["code"], payload["code"]) == (code, code)
        assert (data["speakable"], payload.get("speakable")) == (speakable, speakable)


def _consent_to_polly(*, profile: str, region: str) -> None:
    """Record operator consent for Polly under one profile+region pair."""
    from kiro_crew import aws_consent

    aws_consent.record_grant(
        aws_consent.SERVICE_POLLY,
        profile=profile,
        region=region,
        account="111122223333",
        arn="arn:aws:iam::111122223333:user/test",
        granted_at="2026-08-21T00:00:00+00:00",
    )


class TestVoiceVoices:
    @pytest.fixture(autouse=True)
    def _polly_consented(self, tmp_path_factory, monkeypatch):
        """Consent for Polly under the default profile+region, throwaway home.

        ``aws polly describe-voices`` is consent-gated; refusals are in ``test_aws_consent.py``.
        One grant exists per service, so a case with another profile+region records its own
        (see ``test_voices_returns_list``).
        """
        home = tmp_path_factory.mktemp("voices-consent-home")
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        from kiro_crew.config.loader import config_dir

        config_dir().mkdir(parents=True, exist_ok=True)
        _consent_to_polly(profile="", region="")
        # The gate also verifies the LIVE account, which would spawn the AWS CLI
        # behind this class's `resolve_polly_cli` stub. These cases are about
        # the catalogue, so return a matching identity.
        from kiro_crew import aws_consent

        async def _probe(_profile, _region, *, use_cache=True):
            return aws_consent.Identity(ok=True, account="111122223333")

        monkeypatch.setattr(aws_consent, "probe_identity", _probe)

    @pytest.mark.asyncio
    async def test_voices_returns_list(self, tmp_path, monkeypatch):
        """Test successful voice listing."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="polly", region="us-east-1")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        # This case uses a NON-default profile+region, and a grant is keyed on
        # both, so the class fixture's grant does not cover it.
        _consent_to_polly(profile="polly", region="us-east-1")
        # Reset cache
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)

        mock_data = json.dumps(
            {
                "Voices": [
                    {
                        "Id": "Takumi",
                        "Name": "Takumi",
                        "LanguageName": "Japanese",
                        "LanguageCode": "ja-JP",
                        "Gender": "Male",
                        "SupportedEngines": ["neural", "standard"],
                    },
                    {
                        "Id": "Mizuki",
                        "Name": "Mizuki",
                        "LanguageName": "Japanese",
                        "LanguageCode": "ja-JP",
                        "Gender": "Female",
                        "SupportedEngines": ["standard"],
                    },
                ]
            }
        )

        async def mock_exec(*args, **kwargs):
            proc = MagicMock()
            proc.returncode = 0

            async def comm():
                return mock_data.encode(), b""

            proc.communicate = comm
            return proc

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/local/bin/aws"
        )

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            data = await resp.json()
            assert len(data["voices"]) == 2
            assert data["voices"][0]["id"] == "Mizuki"  # sorted by languageCode+name
            assert "engines" in data["voices"][0]

    @pytest.mark.asyncio
    async def test_voices_uses_cache(self, tmp_path, monkeypatch):
        """Test that cached voices are returned without subprocess call."""
        import time

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cached = [
            {
                "id": "Ruth",
                "name": "Ruth",
                "language": "English",
                "languageCode": "en-US",
                "gender": "Female",
                "engines": ["neural"],
            }
        ]
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", cached)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", time.time())
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice._voices_cache_key", ("", ""), raising=False
        )

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            data = await resp.json()
            assert data["voices"] == cached

    @pytest.mark.asyncio
    async def test_a_cache_from_another_profile_or_region_is_not_served(
        self, tmp_path, monkeypatch
    ):
        """A different account or region has a different catalogue."""
        import time

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        stale = [
            {
                "id": "Old",
                "name": "Old",
                "language": "English",
                "languageCode": "en-US",
                "gender": "Female",
                "engines": ["neural"],
            }
        ]
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", stale)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", time.time())
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice._voices_cache_key",
            ("other", "eu-west-1"),
            raising=False,
        )
        fresh = json.dumps(
            {
                "Voices": [
                    {
                        "Id": "Ruth",
                        "Name": "Ruth",
                        "LanguageName": "English",
                        "LanguageCode": "en-US",
                        "Gender": "Female",
                        "SupportedEngines": ["neural"],
                    }
                ]
            }
        )
        calls = []

        async def mock_exec(*args, **kwargs):
            calls.append(args)
            proc = MagicMock()
            proc.returncode = 0

            async def comm():
                return fresh.encode(), b""

            proc.communicate = comm
            return proc

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/local/bin/aws"
        )

        from kiro_crew.dashboard import chat_voice

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", chat_voice.api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            data = await resp.json()
        assert [v["id"] for v in data["voices"]] == ["Ruth"]
        assert len(calls) == 1
        assert chat_voice._voices_cache_key == ("", "")

    @pytest.mark.asyncio
    async def test_the_command_and_cache_key_use_the_pair_read_at_the_start(
        self, tmp_path, monkeypatch
    ):
        """A config PUT landing mid-request must not split consent, command and key."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)
        calls = []

        async def mock_exec(*args, **kwargs):
            calls.append(args)
            proc = MagicMock()
            proc.returncode = 0

            async def comm():
                return json.dumps({"Voices": []}).encode(), b""

            proc.communicate = comm
            return proc

        def resolve_then_switch():
            # The PUT lands while the handler waits on the CLI lookup.
            mock_vc.aws_profile = "other"
            mock_vc.region = "eu-west-1"
            return "/usr/local/bin/aws"

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.resolve_polly_cli", resolve_then_switch)

        from kiro_crew.dashboard import chat_voice

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", chat_voice.api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
        assert "--profile" not in calls[0] and "--region" not in calls[0]
        assert chat_voice._voices_cache_key == ("", "")

    @pytest.mark.asyncio
    async def test_a_warm_cache_is_not_served_once_polly_is_not_the_provider(
        self, tmp_path, monkeypatch
    ):
        import time

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="system", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        cached = [
            {
                "id": "Ruth",
                "name": "Ruth",
                "language": "English",
                "languageCode": "en-US",
                "gender": "Female",
                "engines": ["neural"],
            }
        ]
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", cached)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", time.time())

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            assert await resp.json() == {"voices": []}

    @pytest.mark.asyncio
    async def test_voices_cli_failure(self, tmp_path, monkeypatch):
        """Test error handling when aws cli fails."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)

        async def mock_exec(*args, **kwargs):
            proc = MagicMock()
            proc.returncode = 1

            async def comm():
                return b"", b"AccessDenied"

            proc.communicate = comm
            return proc

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/local/bin/aws"
        )

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 502

    @pytest.mark.asyncio
    async def test_voices_cli_does_not_inherit_python_env(self, tmp_path, monkeypatch):
        """A Python-based ``aws`` (aws-cli v1) breaks when it imports the
        gateway's own packages, so the child env carries no PYTHONPATH or
        PYTHONHOME while the rest of the environment still reaches it."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)
        monkeypatch.setenv("PYTHONPATH", "/bundle/site-packages")
        monkeypatch.setenv("PYTHONHOME", "/bundle")
        monkeypatch.setenv("MESH2535_KEEP", "kept")
        seen: dict = {}

        async def mock_exec(*args, **kwargs):
            seen.update(kwargs)
            proc = MagicMock()
            proc.returncode = 0
            proc.communicate = AsyncMock(return_value=(b'{"Voices": []}', b""))
            return proc

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/bin/aws"
        )

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200

        env = seen["env"]
        assert "PYTHONPATH" not in env
        assert "PYTHONHOME" not in env
        assert env["MESH2535_KEEP"] == "kept"

    @pytest.mark.asyncio
    async def test_voices_timeout(self, tmp_path, monkeypatch):
        """A timeout answers 504 and ends the child's whole tree: a Windows
        ``aws.cmd`` launcher's CLI child holds the pipes."""
        import asyncio

        from kiro_crew import platform_compat

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)
        tree_kill = AsyncMock()
        monkeypatch.setattr(platform_compat, "kill_process_tree_async", tree_kill)

        async def mock_exec(*args, **kwargs):
            proc = MagicMock(pid=UNALLOCATABLE_PID, returncode=None)
            # First await (under wait_for) times out; the second (the reap
            # after kill) drains the pipes and returns.
            proc.communicate = AsyncMock(side_effect=[asyncio.TimeoutError(), (b"", b"")])
            proc.kill = MagicMock()
            proc.wait = AsyncMock()
            return proc

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/local/bin/aws"
        )

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 504
        tree_kill.assert_awaited_once_with(UNALLOCATABLE_PID, platform_compat.SIGKILL)

    @pytest.mark.asyncio
    async def test_voices_timeout_reaps_child_via_communicate_not_wait(self, tmp_path, monkeypatch):
        """After a timeout kills the describe-voices child, the cleanup must
        call ``communicate()`` -- not ``wait()`` -- so that PIPE buffers are
        drained. A child blocked writing to a full stderr PIPE would hang the
        request handler if only ``wait()`` were used."""
        import asyncio

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)

        proc = MagicMock()
        proc.communicate = AsyncMock(side_effect=[asyncio.TimeoutError(), (b"", b"")])
        proc.kill = MagicMock()
        proc.wait = AsyncMock()

        async def mock_exec(*args, **kwargs):
            return proc

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/local/bin/aws"
        )

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 504

        proc.kill.assert_called_once()
        # The critical pin: reap via communicate(), not wait(). The handler
        # awaits communicate once under wait_for; the reap must award a
        # SECOND await, and wait() must never be touched. (A bare
        # ``communicate.assert_awaited()`` would pass even against a
        # wait()-based reap, so it must be this count/not_awaited shape.)
        assert proc.communicate.await_count == 2
        proc.wait.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_voices_aws_not_found(self, tmp_path, monkeypatch):
        """aws CLI absent from PATH → 200 with empty list, no subprocess spawn."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)

        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: None)
        spawn = AsyncMock()
        monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            data = await resp.json()
            assert data == {"voices": []}
        spawn.assert_not_called()
        # The empty result must NOT be cached — the list should recover
        # as soon as `aws` becomes resolvable.
        from kiro_crew.dashboard import chat_voice

        assert chat_voice._voices_cache is None

    @pytest.mark.asyncio
    async def test_voices_exec_file_not_found(self, tmp_path, monkeypatch):
        """which() succeeds but the exec itself raises FileNotFoundError
        (binary removed in between, or a script with a missing interpreter)
        → same graceful empty-list degrade, no 500."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(provider="polly", aws_profile="", region="")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._voices_cache_ts", 0)

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_polly_cli", lambda: "/usr/local/bin/aws"
        )

        async def mock_exec(*args, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", "aws")

        monkeypatch.setattr("asyncio.create_subprocess_exec", mock_exec)

        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/voices", api_voice_voices)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            data = await resp.json()
            assert data == {"voices": []}


class TestVoiceSystemVoices:
    def _app(self, tmp_path):
        from kiro_crew.dashboard.chat_voice import api_voice_system_voices

        app = web.Application()
        app["state"] = _make_state(tmp_path)
        app.router.add_get("/api/voice/system-voices", api_voice_system_voices)
        return app

    @pytest.fixture(autouse=True)
    def _clear_cache(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._system_voices_cache", None)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._system_voices_cache_ts", 0)

    @pytest.mark.asyncio
    async def test_no_engine_reports_unavailable_without_probing(self, tmp_path, monkeypatch):
        """A host with no engine answers before spawning anything.

        The panel needs this distinct from "engine present, no voices": the
        first needs an install, the second does not.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_system_tts_async", AsyncMock(return_value=None)
        )
        probe = AsyncMock(return_value=[])
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.list_system_voices", probe)

        async with TestClient(TestServer(self._app(tmp_path))) as client:
            resp = await client.get("/api/voice/system-voices")
            assert resp.status == 200
            assert await resp.json() == {"available": False, "voices": []}
        probe.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_lists_voices_and_names_the_engine(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_system_tts_async",
            AsyncMock(return_value=("say", "/usr/bin/say")),
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.list_system_voices",
            AsyncMock(return_value=[{"id": "Alex", "name": "Alex", "language": "en-US"}]),
        )

        async with TestClient(TestServer(self._app(tmp_path))) as client:
            resp = await client.get("/api/voice/system-voices")
            assert resp.status == 200
            data = await resp.json()
        assert data["available"] is True
        assert data["voices"] == [{"id": "Alex", "name": "Alex", "language": "en-US"}]
        # The response carries only what the panel reads; naming the engine
        # would be public HTTP surface with no consumer.
        assert "engine" not in data

    @pytest.mark.asyncio
    async def test_result_is_cached(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_system_tts_async",
            AsyncMock(return_value=("say", "/usr/bin/say")),
        )
        # A second probe would answer differently, so the second response shows
        # whether it came from the cache.
        alex = {"id": "Alex", "name": "Alex", "language": "en-US"}
        probe = AsyncMock(side_effect=[[], [alex]])
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.list_system_voices", probe)

        async with TestClient(TestServer(self._app(tmp_path))) as client:
            first = await (await client.get("/api/voice/system-voices")).json()
            second = await (await client.get("/api/voice/system-voices")).json()
        # An empty list is cached too: it is stable for the life of the install,
        # and re-probing would cost a subprocess per panel visit.
        assert probe.await_count == 1
        assert first["voices"] == second["voices"] == []

    @pytest.mark.asyncio
    async def test_probe_failure_returns_502(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_system_tts_async",
            AsyncMock(return_value=("say", "/usr/bin/say")),
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.list_system_voices",
            AsyncMock(side_effect=RuntimeError("boom")),
        )

        async with TestClient(TestServer(self._app(tmp_path))) as client:
            resp = await client.get("/api/voice/system-voices")
            assert resp.status == 502
            body = await resp.json()
            assert body["error"] == "Failed to retrieve voices"
            # The dashboard renders `error` verbatim into a localized UI, so the
            # machine-readable code is the part it can actually translate.
            assert body["code"] == "system_voices_probe_failed"


class TestSynthesizeProviderRouting:
    """Only Polly can reach the paid sentence stream.

    The system engine and unknown future providers retain the provider-aware
    single-file path rather than falling through to AWS.
    """

    def _mock_vc(self, provider: str):
        return MagicMock(
            provider=provider,
            default_voice="Ruth",
            default_engine="generative",
            default_rate="110%",
            default_pitch="0%",
            aws_profile="",
            region="",
            system_voice="Alex",
        )

    @pytest.mark.asyncio
    async def test_system_provider_uses_the_single_file_path(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", self._mock_vc("system"))

        wav = tmp_path / "out.wav"
        wav.write_bytes(b"RIFF" + b"x" * 200)
        synth = AsyncMock(return_value=str(wav))
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.synthesize_speech", synth)

        async def unreachable(*a, **kw):
            raise AssertionError("Polly streaming must not run for a local provider")
            yield  # noqa: unreachable - keeps this an async generator

        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.streaming_voice_reply", unreachable)

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        app = _make_voice_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/voice/synthesize",
                json={"text": "Hello", "slot": "s1", "request_id": "native-success"},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body["chunks"] == 1
            assert body["request_id"] == "native-success"

        kwargs = synth.await_args.kwargs
        assert kwargs["provider"] == "system"
        assert kwargs["system_voice"] == "Alex"
        # The built-in engine reads speed from the shared rate percentage, so
        # the configured value has to reach it.
        assert kwargs["rate"] == "110%"
        mimes = [
            call[0][1].get("audioMime")
            for call in state.broadcast_ws.call_args_list
            if call[0][0] in ("voice_chunk", "voice_complete")
        ]
        assert mimes == ["audio/wav", "audio/wav"]
        assert all(
            call.args[1]["request_id"] == "native-success" and call.args[1]["slot"] == "s1"
            for call in state.broadcast_ws.call_args_list
        )
        assert not wav.exists()

    @pytest.mark.asyncio
    async def test_system_synthesis_is_cancelled_by_its_request_identity(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard import chat_voice

        monkeypatch.setattr(chat_voice, "_vc", self._mock_vc("system"))
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def synthesize(*_args, **_kwargs):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(chat_voice, "synthesize_speech", synthesize)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        app = _make_voice_app(state)
        async with TestClient(TestServer(app)) as client:
            identity = {"slot": "s1", "request_id": "native-stop"}
            pending = asyncio.create_task(
                client.post("/api/voice/synthesize", json={**identity, "text": "Hello"})
            )
            try:
                await await_until(started, what="voice synthesis started")
                response = await client.post("/api/voice/cancel", json=identity)
                assert response.status == 200
                await await_until(stopped, what="voice synthesis stopped")
                assert not app[chat_voice._VOICE_REQUESTS].tasks
                state.broadcast_ws.assert_not_called()
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("resolved", "expect_in", "expect_not_in"),
        [
            (None, "espeak-ng", "produced no audio"),
            (("say", "/usr/bin/say"), "produced no audio", "espeak-ng"),
        ],
        ids=["engine-absent", "engine-present-but-failed"],
    )
    async def test_system_failure_remedy_matches_why_it_failed(
        self, tmp_path, monkeypatch, resolved, expect_in, expect_not_in
    ):
        """The install remedy is only correct when the engine is actually absent.

        Synthesis also returns None with an engine present (rejected voice, timeout,
        sandbox refusal), so the branch is chosen by probing the engine.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", self._mock_vc("system"))
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.synthesize_speech",
            AsyncMock(return_value=None),
        )
        # Patch where the name is USED, not where it is defined. chat_voice imports
        # it at module scope, so patching the definition site leaves this call
        # bound to the real probe -- the sibling tests above already patch here.
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_voice.resolve_system_tts_async",
            AsyncMock(return_value=resolved),
        )

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        app = _make_voice_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/voice/synthesize",
                json={"text": "Hello", "slot": "s1", "request_id": "native-failed"},
            )
            assert resp.status == 502
            body = await resp.json()
            err = body["error"]
            assert body["request_id"] == "native-failed"
            assert body["code"] == (
                "voice_unavailable" if resolved is None else "voice_synthesis_failed"
            )
            # On voice_unavailable the client speaks the reply itself, so the
            # gateway hands it the cleaned (strip_markdown) text; a present-engine
            # failure keeps the user on the gateway path and carries none.
            if resolved is None:
                assert body["speakable"] == "Hello"
            else:
                assert body["speakable"] is None
        expected_frame = {
            "slot": "s1",
            "request_id": "native-failed",
            "error": err,
            "code": body["code"],
        }
        if resolved is None:
            expected_frame["speakable"] = "Hello"
        state.broadcast_ws.assert_called_once_with("voice_error", expected_frame)
        assert expect_in in err
        assert expect_not_in not in err
        # A remedy naming the wrong provider costs the user the whole debugging
        # session, so the two local providers must not share one message.
        assert "piper" not in err.lower()


def test_every_body_field_the_config_put_reads_goes_through_a_validator():
    """No value from the request body may reach `_vc` via a bare ``str()``.

    ``str({})`` is ``"{}"``, a valid-looking voice name no engine can satisfy. Every
    ``body[...]`` read in ``api_voice_config`` must go to a validator or sit behind an
    ``isinstance`` + membership test, so a new field on bare ``str()`` fails here.
    """
    import ast
    import inspect

    from kiro_crew.dashboard import chat_voice

    # Note what is NOT here: bare ``bool``. It never raises, which reads as safe,
    # but bool("false") is True -- a caller sending the string "false" would
    # persist the opposite setting. Totality is not truth-preservation, and that
    # mistaken reasoning is exactly what this list must not encode.
    SANCTIONED = {
        "validated_config_bool",
        "validated_config_string",
        "validated_language_code",
        "validated_speak_mode",
        "_validate_rate",
        "_validate_pitch",
    }

    source = inspect.getsource(chat_voice.api_voice_config)
    tree = ast.parse(textwrap.dedent(source))

    # Every Call node's arguments, mapped to the callee name, so a body[...] read
    # can be attributed to the call that wraps it.
    wrapped: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            for arg in node.args:
                for inner in ast.walk(arg):
                    wrapped[id(inner)] = name or "<unknown>"

    # `x in VALID_*` / isinstance(...) guards protect provider and engine, which
    # are validated by membership rather than by coercion.
    guarded: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.In):
            # A ``VALID_*`` set, or ``valid_providers()``: the built-in providers
            # plus the edition's registered ones.
            comparator = node.comparators[0]
            if isinstance(comparator, ast.Call):
                comparator = comparator.func
            target = getattr(comparator, "id", "")
            if target.startswith("VALID_") or target == "valid_providers":
                for inner in ast.walk(node.left):
                    if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
                        guarded.add(inner.value)

    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript):
            continue
        if getattr(node.value, "id", None) != "body":
            continue
        key = getattr(node.slice, "value", None)
        if not isinstance(key, str):
            continue  # a loop variable; the loop body is checked by its own call
        if key in guarded:
            continue
        callee = wrapped.get(id(node))
        if callee not in SANCTIONED:
            offenders.append(f"body[{key!r}] reaches _vc via {callee or 'no call'}")

    assert not offenders, "every config-PUT field must go through a validator; found: " + "; ".join(
        sorted(offenders)
    )


class TestSandboxRefusalReachesTheUser:
    """A fail-closed sandbox must reach the CHAT SURFACE, not only the log.

    The remedy prose lives in ``SandboxUnavailableError`` and nowhere else. A
    provider that collapses it into a generic "no audio" leaves the one fact that
    would fix the host — that the sandbox refused, and what to do about it —
    discoverable only by reading the gateway log.
    """

    _PROSE = "SANDBOX-REMEDY-SENTINEL: set agent.sandbox_allow_unsandboxed_exec=true"

    @pytest.mark.asyncio
    async def test_system_refusal_is_relayed_with_the_sandbox_prose(self, tmp_path, monkeypatch):
        """The non-streaming branch reports the refusal, not a config guess.

        A config-shaped message for a sandbox refusal sends the operator to check
        settings that are already correct.
        """
        from kiro_crew.sandbox import SandboxUnavailableError

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            provider="system",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        async def refuse(*a, **kw):
            raise SandboxUnavailableError(self._PROSE, "no_backend", "not Linux")

        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.synthesize_speech", refuse)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        state.notify = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post(
                "/api/voice/synthesize", json={"text": "hi", "slot": "s1", "request_id": "rq1"}
            )
            assert resp.status == 502
            body = await resp.json()
            # Auto-speak sends one request per sentence, and a caller picks its own
            # slot. A DIFFERENT slot must still not raise a second notification:
            # the refusal is a host-level property, so the throttle keys on the
            # sandbox kind alone and request data never enters a long-lived key.
            await client.post("/api/voice/synthesize", json={"text": "again", "slot": "s2"})
        assert self._PROSE in body["error"], "the sandbox's own remedy must be relayed"
        assert "espeak-ng" not in body["error"], "must not blame the engine install"
        # A localized UI cannot translate the relayed prose, so the refusal also
        # carries a machine-readable id -- and it names the KIND, since that is
        # what decides which remedy the prose describes.
        assert body["code"] == "sandbox_no_backend"
        # The refusal reaches a surface the user actually sees. Neither the 502 nor
        # the voice_error broadcast does: both auto-speak call sites discard the
        # rejected request, and no dashboard code consumes "voice_error".
        assert state.notify.call_count == 1, "one notification per sandbox kind, not per slot"
        assert self._PROSE in state.notify.call_args[0][2], "the remedy must survive"
        # The dashboard learns about it too, not just the HTTP caller.
        errors = [c for c in state.broadcast_ws.call_args_list if c[0][0] == "voice_error"]
        assert errors, "a voice_error must be broadcast"
        payload = errors[0][0][1]
        assert self._PROSE in payload["error"]
        # The dashboard's voice_error handler drops any event without a
        # request_id and keys its generic failure off `code`, so a broadcast
        # missing either is discarded before it reaches that surface at all.
        assert payload["request_id"] == "rq1"
        assert payload["code"] == "sandbox_no_backend"

    @pytest.mark.asyncio
    async def test_polly_refusal_is_relayed_with_the_sandbox_prose(self, tmp_path, monkeypatch):
        """The Polly (streaming) branch relays it too.

        Covered explicitly because the two providers take DIFFERENT endpoint
        branches -- the system engine is one local WAV, Polly is sentence-chunked -- so fixing
        only the branch named in the report would have left the other silent.
        """
        from kiro_crew.sandbox import SandboxUnavailableError

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            provider="polly",
            default_voice="Joanna",
            default_engine="neural",
            default_rate="100%",
            default_pitch="0%",
            aws_profile="",
            region="us-east-1",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        async def refuse(*a, **kw):
            raise SandboxUnavailableError(self._PROSE, "no_backend", "not Linux")
            yield  # pragma: no cover - makes this an async generator

        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.streaming_voice_reply", refuse)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        state.notify = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "hi", "slot": "s1"})
            # Identical to the system branch, not merely "an error": Polly reaches
            # the sandbox through the streaming path, and falling to the generic
            # handler there would report 500 with no notification -- the remedy
            # invisible on a Polly host, which is the defect being fixed.
            assert resp.status == 502
            body = await resp.json()
        assert self._PROSE in body["error"], "the sandbox's own remedy must be relayed"
        assert body["code"] == "sandbox_no_backend"
        assert state.notify.call_count == 1, "the user-visible surface must fire here too"
        assert self._PROSE in state.notify.call_args[0][2]

    @pytest.mark.asyncio
    async def test_a_transient_refusal_never_gains_the_opt_in_advice(self, tmp_path, monkeypatch):
        """The endpoint must add no remedy of its own.

        For ``transient`` the sandbox says retry and never to disable isolation, so the
        ``allow_unsandboxed_exec`` key must be absent unless the sandbox supplied it.
        """
        from kiro_crew.sandbox import SandboxUnavailableError

        transient = "This looks TRANSIENT (momentary resource pressure). Do NOT disable; retry."
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        mock_vc = MagicMock(
            provider="system",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", mock_vc)

        async def refuse(*a, **kw):
            raise SandboxUnavailableError(transient, "transient", "fork: EAGAIN")

        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.synthesize_speech", refuse)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        # Mocked like the sibling refusal tests: the real notification bus hands the
        # write to an executor, and a backlogged worker can land it after pytest has
        # removed `tmp_path` -- recreating the directory as residue.
        state.notify = MagicMock()
        async with TestClient(TestServer(_make_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "hi", "slot": "s1"})
            body = await resp.json()
        assert transient in body["error"]
        assert "sandbox_allow_unsandboxed_exec" not in body["error"]
        # The code tracks the kind, so a client can tell "retry shortly" apart
        # from "this host will never synthesize" without parsing the prose.
        assert body["code"] == "sandbox_transient"
