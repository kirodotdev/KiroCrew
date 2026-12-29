"""The one-line usage-data notice on CLI and headless starts (``metrics.notice``).

Drives the real check against a real data home: the loaded config, the consent
resolution in ``metrics.provider`` and the stamp file.
"""

from __future__ import annotations

import io
import json
from concurrent.futures import Future
from pathlib import Path

import pytest

from kiro_crew.beacon import PRIVACY_NOTICE_VERSION
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.metrics import notice


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The suite pins KIROCREW_TELEMETRY=0 for every test; this module is about
    # the default, so it starts from no env pin at all.
    for name in ("KIROCREW_TELEMETRY", "DO_NOT_TRACK", "KIROCREW_TELEMETRY_DISABLED"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _write(home: Path, doc: dict) -> None:
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")


def _run() -> tuple[bool, str]:
    out = io.StringIO()
    printed = notice.maybe_print_notice(KiroCrewConfig.load(), stream=out)
    return printed, out.getvalue()


def test_prints_once_on_a_default_install(home: Path) -> None:
    printed, text = _run()
    assert printed is True
    assert text.strip() == notice.NOTICE_TEXT
    assert "kirocrew telemetry disable" in text and "DO_NOT_TRACK=1" in text
    assert (home / notice.NOTICE_STAMP_FILE).is_file()
    # The second start stays quiet.
    assert _run() == (False, "")


@pytest.mark.parametrize("sends", [True, False])
def test_names_only_do_not_track_while_the_environment_pins_recording_on(
    home: Path, monkeypatch: pytest.MonkeyPatch, sends: bool
) -> None:
    """``telemetry disable`` writes the config, which that variable overrides."""
    from kiro_crew.metrics import kiro_export

    monkeypatch.setattr(kiro_export, "destinations", lambda: ("kiro",) if sends else ())
    monkeypatch.setenv("KIROCREW_TELEMETRY", "1")
    printed, text = _run()
    assert printed is True
    assert text.rstrip().endswith("set DO_NOT_TRACK=1.")
    assert "telemetry disable" not in text


def test_the_notice_is_not_a_recorded_choice(home: Path) -> None:
    """Printing must not acknowledge the notice: export stays off until enable."""
    _run()
    assert KiroCrewConfig.load().dashboard.privacy_ack_version == 0


def test_silent_once_the_current_notice_was_acknowledged(home: Path) -> None:
    _write(home, {"dashboard": {"privacy_ack_version": PRIVACY_NOTICE_VERSION}})
    assert _run() == (False, "")
    assert not (home / notice.NOTICE_STAMP_FILE).exists()


@pytest.mark.parametrize(
    "doc",
    [
        {"telemetry": {"enabled": False}},
        # The heartbeat-off rule: recording loads as off, so nothing to tell.
        {"telemetry": {"beacon_enabled": False}},
    ],
)
def test_silent_when_recording_is_off_in_config(home: Path, doc: dict) -> None:
    _write(home, doc)
    assert _run() == (False, "")


@pytest.mark.parametrize(("name", "value"), [("KIROCREW_TELEMETRY", "0"), ("DO_NOT_TRACK", "1")])
def test_silent_when_an_env_var_turns_recording_off(
    home: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    assert _run() == (False, "")


def test_prints_again_when_the_stamp_cannot_be_written(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(*args: object, **kwargs: object) -> None:
        raise OSError("read-only data home")

    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", _refuse)
    assert _run()[0] is True
    assert _run()[0] is True


@pytest.mark.parametrize("error", [None, OSError("dropped")])
def test_a_queued_line_is_stamped_only_once_it_is_written(
    home: Path, error: OSError | None
) -> None:
    stamp = home / notice.NOTICE_STAMP_FILE

    class _Queued(io.StringIO):
        def written(self) -> Future[None]:
            assert notice.NOTICE_TEXT in self.getvalue() and not stamp.exists()
            done: Future[None] = Future()
            done.set_exception(error)
            return done

    assert notice.maybe_print_notice(stream=_Queued()) is (error is None)
    assert stamp.exists() is (error is None)


def test_an_unreadable_config_prints_nothing_and_never_raises(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(cls: object) -> None:
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
    out = io.StringIO()
    assert notice.maybe_print_notice(stream=out) is False
    assert out.getvalue() == ""


def test_the_boot_path_does_not_wait_for_the_notice(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway starts the notice on a daemon thread and goes on booting."""
    started = []
    release = __import__("threading").Event()

    def _slow(cfg: object = None, **kwargs: object) -> bool:
        started.append(cfg)
        release.wait(5)
        return True

    monkeypatch.setattr(notice, "maybe_print_notice", _slow)
    thread = notice.print_notice_in_background(None)
    # Returned while the notice is still blocked.
    assert thread.daemon is True
    assert thread.is_alive()
    release.set()
    thread.join(5)
    assert started == [None]


def test_cli_chat_shows_the_notice_before_it_starts_a_provider(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`kirocrew chat` records metrics from its first provider start, so the
    notice must be asked for before anything is built."""
    import asyncio

    from kiro_crew import cli_chat
    from kiro_crew.metrics import notice

    class _Stop(Exception):
        pass

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seen: list[object] = []

    def _record(cfg: object = None, **_kwargs: object) -> None:
        seen.append(cfg)
        raise _Stop

    monkeypatch.setattr(notice, "print_notice_in_background", _record)
    with pytest.raises(_Stop):
        asyncio.run(cli_chat._chat("hi", None))
    assert len(seen) == 1
