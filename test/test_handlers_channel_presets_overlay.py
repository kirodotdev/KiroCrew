"""``GET /api/channels/presets`` serves the presets the config load is told to use.

config.local.json is the overlay whose keys win over config.json, and
``kirocrew config set --local channel_presets`` saves there and answers ok, so
the New Channel dialog offers the overlay's list, an overlay edit is seen on the
next request, and ``config get`` prints what the route serves.
"""

from __future__ import annotations

import argparse
import errno
import json
import os

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import loader as L
from kiro_crew.config.loader import config_local_path, config_path
from kiro_crew.dashboard import handlers_channel


def _team(name: str) -> list[dict]:
    return [{"id": name, "label": name, "agents": [{"role": f"{name} lead", "task": "{topic}"}]}]


BASE = {"channel_presets": _team("base")}
OVERLAY = {"channel_presets": _team("local")}


def _write(path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    path.write_text(text, encoding="utf-8")
    L._invalidate_config_cache()


async def _served() -> list[dict]:
    resp = await handlers_channel.api_channel_presets(
        make_mocked_request("GET", "/api/channels/presets")
    )
    assert resp.status == 200
    return json.loads(resp.body)["presets"]


@pytest.mark.asyncio
async def test_overlay_presets_are_served() -> None:
    _write(config_path(), BASE)
    _write(config_local_path(), OVERLAY)
    assert await _served() == OVERLAY["channel_presets"]


@pytest.mark.asyncio
async def test_an_overlay_edit_after_a_read_is_served() -> None:
    _write(config_path(), BASE)
    assert await _served() == BASE["channel_presets"]  # cached on this read
    _write(config_local_path(), OVERLAY)  # config.json untouched
    assert await _served() == OVERLAY["channel_presets"]
    config_local_path().unlink()
    assert await _served() == BASE["channel_presets"]


@pytest.mark.asyncio
async def test_a_same_size_same_mtime_overlay_replace_is_served() -> None:
    _write(config_path(), BASE)
    _write(config_local_path(), {"channel_presets": _team("aaaa")})
    assert await _served() == _team("aaaa")  # cached on this read
    st = config_local_path().stat()
    fresh = config_local_path().with_name("config.local.json.new")
    fresh.write_text(json.dumps({"channel_presets": _team("bbbb")}), encoding="utf-8")
    os.utime(fresh, ns=(st.st_atime_ns, st.st_mtime_ns))
    replace_with_retry(fresh, config_local_path())  # an atomic replace, size and mtime kept
    assert config_local_path().stat().st_size == st.st_size
    assert await _served() == _team("bbbb")


@pytest.mark.asyncio
async def test_a_preset_without_an_agents_list_is_not_served() -> None:
    incomplete = {"id": "review", "label": "Review"}
    _write(config_path(), BASE)
    _write(config_local_path(), {"channel_presets": [incomplete, *_team("local"), "x"]})
    assert await _served() == _team("local")
    _write(config_local_path(), {"channel_presets": [incomplete, {**incomplete, "agents": "x"}]})
    assert await _served() == handlers_channel._DEFAULT_PRESETS


@pytest.mark.asyncio
async def test_an_empty_preset_list_serves_the_built_ins() -> None:
    _write(config_path(), BASE)
    _write(config_local_path(), {"channel_presets": []})
    assert await _served() == handlers_channel._DEFAULT_PRESETS


@pytest.mark.asyncio
async def test_a_second_preset_with_the_same_id_is_not_served(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _team("team"), [{**_team("team")[0], "label": "second"}]
    _write(config_local_path(), {"channel_presets": [*first, *second, *_team("other")]})
    with caplog.at_level("WARNING", logger=handlers_channel.__name__):
        assert await _served() == [*first, *_team("other")]
    assert "channel_presets: 1 preset(s)" in caplog.text


AGENT = {"role": "lead", "task": "{topic}"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "preset",
    [
        {"id": "x", "agents": [None]},
        {"id": "x", "agents": [{**AGENT, "role": 3}]},
        {"id": "x", "agents": [{**AGENT, "task": ["t"]}]},
        {"id": "x", "agents": [{**AGENT, "is_orchestrator": "false"}]},
        {"id": "x", "label": {"en": "X"}, "agents": [AGENT]},
        {"id": "", "agents": [AGENT]},
        {"label": "X", "agents": [AGENT]},
    ],
    ids=[
        "null-agent",
        "non-string-role",
        "non-string-task",
        "non-boolean-orchestrator",
        "object-label",
        "empty-id",
        "no-id",
    ],
)
async def test_a_preset_the_dialog_cannot_render_is_not_served(preset) -> None:
    _write(config_local_path(), {"channel_presets": [preset, *_team("local")]})
    assert await _served() == _team("local")


@pytest.mark.asyncio
async def test_an_overlay_read_failure_that_clears_is_read_again(monkeypatch) -> None:
    real_read = L.read_endorsed_config_text
    failing = {"on": True}

    def read(path):
        if failing["on"] and path == config_local_path():
            raise OSError(errno.EIO, "I/O error", str(path))
        return real_read(path)

    monkeypatch.setattr(L, "read_endorsed_config_text", read)  # the facade patches every holder
    _write(config_path(), BASE)
    _write(config_local_path(), OVERLAY)
    assert await _served() == BASE["channel_presets"]
    failing["on"] = False  # both files and their stat signatures unchanged
    assert await _served() == OVERLAY["channel_presets"]


def test_config_get_prints_what_the_route_serves(capsys: pytest.CaptureFixture) -> None:
    from kiro_crew.cli_config import _run_config_cmd

    _write(config_path(), BASE)
    _write(config_local_path(), OVERLAY)
    _run_config_cmd(argparse.Namespace(config_action="get", key="channel_presets"))
    printed = json.loads(capsys.readouterr().out)
    assert printed == handlers_channel._load_presets() == OVERLAY["channel_presets"]


# Inputs the fix leaves as on the pin.


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overlay",
    [{"agent": {"log_level": "debug"}}, "{not json", ["not", "an", "object"]],
    ids=["overlay-without-presets", "malformed-overlay", "non-object-overlay"],
)
async def test_an_overlay_that_sets_no_presets_leaves_config_json_in_effect(overlay) -> None:
    _write(config_path(), BASE)
    _write(config_local_path(), overlay)
    assert await _served() == BASE["channel_presets"]


@pytest.mark.asyncio
async def test_no_config_files_serve_the_built_in_presets() -> None:
    assert not config_path().exists() and not config_local_path().exists()
    assert await _served() == handlers_channel._DEFAULT_PRESETS


@pytest.mark.asyncio
async def test_a_wrong_typed_overlay_list_falls_back_to_built_ins() -> None:
    _write(config_path(), BASE)
    _write(config_local_path(), {"channel_presets": "not-a-list"})
    assert await _served() == handlers_channel._DEFAULT_PRESETS
