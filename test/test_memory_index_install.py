"""The gateway installs usearch the first time the memory index is turned on."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import extras
from kiro_crew.dashboard import memory_index_install as mii
from kiro_crew.dashboard.handlers.memory import _redact_pip_stderr
from kiro_crew.memory_index import store_index
from kiro_crew.testing.synthetic_credentials import B64, synth


def _cfg(mode: str = "on", backend: str = "local") -> Any:
    return SimpleNamespace(
        memory=SimpleNamespace(index=SimpleNamespace(mode=mode, backend=backend))
    )


class _State:
    def __init__(self) -> None:
        self.notes: list[tuple[str, str, str, dict]] = []

    def notify(self, kind: str, title: str, body: str, **kw: Any) -> None:
        self.notes.append((kind, title, body, kw))


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # `_switched_off` / `_tried_since` are reset by the suite floor
    # (conftest_resets_memory_index).
    _floor_monkeypatch.setattr(mii, "_lock", mii.LoopBoundLock())
    _floor_monkeypatch.setattr(store_index, "_backend_installs", 0)
    # The suite floor turns the install off; these tests drive it.
    _floor_monkeypatch.delenv(mii.SKIP_INSTALL_ENV, raising=False)


def _present(monkeypatch: pytest.MonkeyPatch, *answers: bool) -> list[bool]:
    left = list(answers)
    monkeypatch.setattr(mii, "_installed", lambda: left.pop(0) if len(left) > 1 else left[0])
    return left


def test_only_an_index_on_the_local_backend_wants_usearch() -> None:
    assert mii.wanted(_cfg("on"))
    assert mii.wanted(_cfg("shadow"))
    assert not mii.wanted(_cfg("off"))
    assert not mii.wanted(_cfg("on", backend="exact"))
    assert not mii.wanted(SimpleNamespace())


def test_a_switch_on_installs_once_and_reopens_failed_indexes(monkeypatch) -> None:
    _present(monkeypatch, False, True)
    install = AsyncMock(return_value="")
    monkeypatch.setattr(mii, "_pip_install", install)
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))
    asyncio.run(mii.ensure(state, _cfg("on")))

    assert install.await_count == 1
    assert store_index._backend_installs == 1
    assert state.notes == []


def test_nothing_installs_when_usearch_is_already_there(monkeypatch) -> None:
    _present(monkeypatch, True)
    install = AsyncMock(return_value="")
    monkeypatch.setattr(mii, "_pip_install", install)

    asyncio.run(mii.ensure(_State(), _cfg("shadow")))

    install.assert_not_awaited()
    # usearch already present after a failed open: turning the index on retries that open.
    assert store_index._backend_installs == 1


def test_a_failure_is_one_log_line_and_no_notification(monkeypatch, caplog) -> None:
    # The index is on by default, so this runs on hosts where it cannot work; the
    # person can do nothing about it there, so nothing rings.
    _present(monkeypatch, False)
    install = AsyncMock(return_value="usearch has no package for this computer")
    monkeypatch.setattr(mii, "_pip_install", install)
    state = _State()

    with caplog.at_level("WARNING", logger=mii.logger.name):
        asyncio.run(mii.ensure(state, _cfg("on")))
        asyncio.run(mii.ensure(state, _cfg("on")))  # a later reload does not retry

    assert install.await_count == 1
    assert store_index._backend_installs == 0
    assert state.notes == []
    [record] = [r for r in caplog.records if r.name == mii.logger.name]
    assert "usearch has no package for this computer" in record.getMessage()


def test_turning_it_off_and_on_again_tries_once_more(monkeypatch) -> None:
    _present(monkeypatch, False)
    install = AsyncMock(return_value="the download took too long")
    monkeypatch.setattr(mii, "_pip_install", install)
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))
    asyncio.run(mii.ensure(state, _cfg("off")))
    asyncio.run(mii.ensure(state, _cfg("on")))

    assert install.await_count == 2
    assert state.notes == []


def test_an_index_that_stays_off_changes_no_state() -> None:
    # Every gateway boot with the index turned off runs this; a second boot must not
    # move a module global (test/integration/test_boot_smoke.py).
    asyncio.run(mii.ensure(_State(), _cfg("off")))
    asyncio.run(mii.ensure(_State(), _cfg("off")))

    assert (mii._switched_off, mii._tried_since) == (0, None)


def test_an_install_that_does_not_load_is_a_failure(monkeypatch, caplog) -> None:
    _present(monkeypatch, False)
    monkeypatch.setattr(mii, "_pip_install", AsyncMock(return_value=""))
    state = _State()

    with caplog.at_level("WARNING", logger=mii.logger.name):
        asyncio.run(mii.ensure(state, _cfg("on")))

    assert store_index._backend_installs == 0
    assert state.notes == []
    assert "usearch installed but does not load" in caplog.text


def test_a_raising_install_is_logged_instead_of_raising(monkeypatch, caplog) -> None:
    _present(monkeypatch, False)
    monkeypatch.setattr(mii, "_pip_install", AsyncMock(side_effect=OSError("disk full")))
    state = _State()

    with caplog.at_level("WARNING", logger=mii.logger.name):
        asyncio.run(mii.ensure(state, _cfg("on")))

    assert state.notes == []
    assert "OSError: disk full" in caplog.text


@pytest.mark.parametrize(
    "stderr, reason",
    [
        (
            "ERROR: Could not find a version that satisfies the requirement usearch<3,>=2.26.6"
            " (from versions: none)\nERROR: No matching distribution found for usearch<3,>=2.26.6\n",
            "pip found no usearch it could install (no network, or no wheel for this computer)",
        ),
        (
            "ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied\n"
            "\n[notice] A new release of pip is available: 25.0.1 -> 26.3\n"
            "[notice] To update, run: pip install --upgrade pip\n",
            "ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied",
        ),
        ("", "pip could not install usearch"),
    ],
)
def test_the_logged_reason_is_the_real_one(stderr: str, reason: str) -> None:
    # pip's own "a newer pip exists" notice was the reason a read-only interpreter got.
    assert mii._failure_reason(stderr) == reason


def test_the_desktop_bundle_is_never_written(monkeypatch) -> None:
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: True)
    pip = AsyncMock()
    monkeypatch.setattr(mii, "_ensure_pip_available", pip)

    reason = asyncio.run(mii._pip_install())

    assert "desktop app" in reason
    pip.assert_not_awaited()


def test_pip_installs_the_extras_pin_from_wheels_in_the_sandbox(monkeypatch) -> None:
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mii, "_ensure_pip_available", AsyncMock(return_value=(True, "")))
    seen: dict[str, Any] = {}

    async def _wrap(argv, **kw):
        seen["argv"], seen["mode"] = argv, kw["mode"]
        return argv, None

    proc = MagicMock(returncode=1)
    proc.communicate = AsyncMock(
        return_value=(b"", b"ERROR: No matching distribution found for usearch<3,>=2.26.6\n")
    )

    async def _spawn(*argv, **kw):
        seen["env"] = kw["env"]
        return proc

    monkeypatch.setattr(mii, "wrap_argv_async", _wrap)
    monkeypatch.setattr(mii, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(mii, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(mii, "minimal_env", lambda: {"PATH": "/usr/bin"})

    reason = asyncio.run(mii._pip_install())

    assert (
        reason
        == "pip found no usearch it could install (no network, or no wheel for this computer)"
    )
    assert seen["mode"] == "standard"
    assert seen["env"] == {"PATH": "/usr/bin"}
    # Only wheels pinned by sha256 in the memory-index hash lock are installed.
    assert "--require-hashes" in seen["argv"] and "--no-deps" in seen["argv"]
    assert str(extras.ACCELERATOR_LOCKS_DIR / "memory-index.txt") in seen["argv"]
    assert "--only-binary=:all:" in seen["argv"]


def test_no_sandbox_is_a_reason_not_an_unsandboxed_install(monkeypatch) -> None:
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mii, "_ensure_pip_available", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(
        mii,
        "wrap_argv_async",
        AsyncMock(side_effect=mii.SandboxUnavailableError("no backend", "no_backend", "none")),
    )
    spawn = AsyncMock()
    monkeypatch.setattr(mii, "create_subprocess_limited", spawn)

    assert "no sandbox" in asyncio.run(mii._pip_install())
    spawn.assert_not_awaited()


def test_the_harness_switch_skips_the_install(monkeypatch) -> None:
    monkeypatch.setenv(mii.SKIP_INSTALL_ENV, "1")
    _present(monkeypatch, False)
    install = AsyncMock(return_value="")
    monkeypatch.setattr(mii, "_pip_install", install)

    asyncio.run(mii.ensure(_State(), _cfg("on")))

    install.assert_not_awaited()
    assert store_index._backend_installs == 0


def test_a_harness_gateway_never_installs_into_the_test_interpreter(monkeypatch, tmp_path) -> None:
    from kiro_crew.testing.harness import harness_environment

    monkeypatch.delenv(mii.SKIP_INSTALL_ENV, raising=False)
    assert harness_environment(tmp_path, tmp_path)[mii.SKIP_INSTALL_ENV] == "1"
    monkeypatch.setenv(mii.SKIP_INSTALL_ENV, "0")
    assert harness_environment(tmp_path, tmp_path)[mii.SKIP_INSTALL_ENV] == "0"


#: One pip -q retry warning; pip prints one per attempt, then its verdict.
_RETRY = (
    "WARNING: Retrying (Retry(total={n}, connect=None, read=None, redirect=None, status=None))"
    " after connection broken by '{cause}': /simple/usearch/\n"
)
_TIMED_OUT = (
    "ConnectTimeoutError(<HTTPSConnection(host='pypi.org', port=443) at 0xffff934526c0>,"
    " 'Connection to pypi.org timed out. (connect timeout=15)')"
)
_REFUSED = (
    "NewConnectionError('<HTTPSConnection(host='pypi.org', port=443) at 0xffff934526c0>:"
    " Failed to establish a new connection: [Errno 111] Connection refused')"
)
_NO_MATCH = (
    "ERROR: Could not find a version that satisfies the requirement usearch==2.26.6"
    " (from versions: none)\nERROR: No matching distribution found for usearch==2.26.6\n"
)
_NO_USEARCH = "pip found no usearch it could install (no network, or no wheel for this computer)"
_NO_SPACE = (
    "ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device"
)
_HASHES = (
    "ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE. If you have"
    " updated the package versions, please update the hashes.\n"
    "    usearch==2.26.6 from https://files.pythonhosted.org/packages/usearch-2.26.6.whl:\n"
    f"        Expected sha256 {'0' * 64}\n             Got        {'1' * 64}\n"
)
_VALUE = synth(20, seed=3)


def _retries(cause: str, count: int = 5) -> str:
    """pip's retry warnings for *count* attempts, counting down as pip prints them."""
    return "".join(_RETRY.format(n=n, cause=cause) for n in reversed(range(count)))


def _failing_pip(monkeypatch: pytest.MonkeyPatch, stderr: str) -> None:
    """The sandboxed pip run exits 1 with *stderr*."""
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mii, "_ensure_pip_available", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(mii, "wrap_argv_async", AsyncMock(side_effect=lambda a, **kw: (a, None)))
    monkeypatch.setattr(mii, "cgroup_scope_argv", lambda argv: argv)
    proc = MagicMock(returncode=1)
    proc.communicate = AsyncMock(return_value=(b"", stderr.encode()))
    monkeypatch.setattr(mii, "create_subprocess_limited", AsyncMock(return_value=proc))
    monkeypatch.setattr(mii, "minimal_env", lambda: {"PATH": "/usr/bin"})


def test_an_offline_install_logs_the_reason_written_for_it(monkeypatch, caplog) -> None:
    # pip's five retries (about 1,400 bytes) fill the 500 characters of its stderr
    # the reason is read from, so its verdict is past them.
    stderr = _retries(_TIMED_OUT) + _NO_MATCH
    assert len(stderr) > 1400
    monkeypatch.delenv(mii.SKIP_INSTALL_ENV, raising=False)
    _present(monkeypatch, False)
    _failing_pip(monkeypatch, stderr)

    with caplog.at_level("WARNING", logger=mii.logger.name):
        asyncio.run(mii.ensure(_State(), _cfg("on")))

    [record] = [r for r in caplog.records if r.name == mii.logger.name]
    assert record.getMessage() == (
        f"memory index: usearch did not install ({_NO_USEARCH}); recall reads every memory"
    )


@pytest.mark.parametrize(
    ("stderr", "reason"),
    [
        pytest.param(_retries(_REFUSED) + _NO_MATCH, _NO_USEARCH, id="offline-refused"),
        pytest.param(_NO_MATCH, _NO_USEARCH, id="no-wheel"),
        pytest.param(_retries(_TIMED_OUT, 1) + _NO_MATCH, _NO_USEARCH, id="one-retry"),
        pytest.param(
            "ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied\n"
            "\n[notice] A new release of pip is available: 25.0.1 -> 26.3\n",
            "ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied",
            id="read-only-interpreter",
        ),
        pytest.param(
            f"{_NO_SPACE}\nWARNING: There was an error checking the latest version of pip.\n",
            _NO_SPACE,
            id="a-warning-after-the-error",
        ),
        pytest.param(_HASHES, _HASHES.splitlines()[0][:200], id="hash-mismatch"),
        pytest.param(
            f"ERROR: password:\n{_VALUE}\nWARNING: There was an error checking the latest version.\n",
            "ERROR: password:",
            id="a-line-after-the-error",
        ),
        pytest.param(
            _retries(_TIMED_OUT, 1), _RETRY.format(n=0, cause=_TIMED_OUT)[:200], id="warnings-only"
        ),
        pytest.param("", "pip could not install usearch", id="no-output"),
    ],
)
def test_the_reason_is_pips_verdict_not_its_warnings(monkeypatch, stderr, reason) -> None:
    _failing_pip(monkeypatch, stderr)

    assert asyncio.run(mii._pip_install()) == reason


def test_the_verdict_is_still_redacted(monkeypatch) -> None:
    secret = synth(20, seed=7279)
    verdict = f"ERROR: HTTP error 401 while getting https://ci-bot:{secret}@pypi.corp.example/\n"
    _failing_pip(monkeypatch, _retries(_TIMED_OUT) + verdict)

    reason = asyncio.run(mii._pip_install())

    assert reason.startswith("ERROR: HTTP error 401 while getting ")
    assert secret not in reason and "[REDACTED: credential]" in reason


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_key_begun_on_a_warning_line_is_still_masked(monkeypatch, newline) -> None:
    # The redaction reads the whole stderr before pip's warnings are set aside, so a
    # key whose header is on a retry warning line is masked where its body goes on.
    body = synth(64, B64, seed=198)
    header = "WARNING: Retrying -----BEGIN " + "PRIVATE KEY-----"
    stderr = f"{header}{newline}{body}{newline}"
    _failing_pip(monkeypatch, stderr)

    reason = asyncio.run(mii._pip_install())

    assert body not in reason and reason == "[REDACTED: credential]"
    # The second pass, in _redact_pip_stderr, leaves main's mask as it is.
    masked = _redact_pip_stderr(stderr.encode()).splitlines(keepends=True)
    assert mii._pip_verdict(stderr.encode()) == "".join(masked[1:])
