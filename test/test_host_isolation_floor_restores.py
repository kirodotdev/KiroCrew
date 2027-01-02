"""The isolation floor's between-test restores, each proven on the real fixture code.

Production sets some process-global state once and never resets it, so a test that
changes it would hand the change to the next test; the rootdir conftest puts it back.
Covers the dynamic ``JIRA_TOKEN_<HEX>`` credential keys, the inherited shell preloads
``name_grant`` refuses, the Kiro Crew overrides a shell exports, the logging record
factory, logger levels, the CLI log queue listener, the environment CLI startup mutates,
the hooks dispatcher globals, the globals a gateway wires once at boot (relay ingress,
the dashboard state's hooks), the adoption pin table's caches, the skills loaders a test
opened, and the standard library's ``ssl.SSLContext`` after a truststore injection. The
other floor guards are in ``test_host_isolation_floor.py`` and the worker budget in
``test_host_isolation_floor_worker_budget.py``; the conftest loader comes from
``host_isolation_floor_helpers.py``.
"""

from __future__ import annotations

import io
import json
import logging
import os
import queue
import random
import ssl
import subprocess
import sys
from logging.handlers import QueueListener
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest_floor_home import _SHELL_OVERRIDES
from host_isolation_floor_helpers import (
    _REPO_ROOT,
    _root,
)

from kiro_crew import cli, cli_log_files
from kiro_crew.log_redaction import install_log_redaction
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

# ── driving the floor's own between-test restores ─────────────────────────


def _autouse_marker(definition):
    return getattr(definition, "_fixture_function_marker", None) or getattr(
        definition, "_pytestfixturefunction", None
    )


def _autouse_floor_generator(name: str):
    """The plain generator function behind one of the rootdir conftest's per-test floors.

    The floor tests below drive one setup -> teardown cycle of the REAL floor code,
    which is what lets a SINGLE test observe the restore the floor performs between
    tests. An injector/observer pair cannot do that reliably: pytest-split partitions
    the collected suite into shard groups BEFORE xdist runs, so it can place the two
    halves in different CI shards regardless of any ``xdist_group`` mark, and an
    observer whose meaning depends on which test ran before it is unprovable in a
    sharded run.

    Asserts the floor is still ARMED on the way through: its guarantee is that it
    fires around every test, and one demoted to a plain helper would still pass a
    direct drive. Armed means one of two things. It is an autouse fixture of the
    rootdir conftest; or it is a ``@floor_guard`` the conftest binds, placed in a
    sealed segment whose fixture is a function-scoped autouse fixture of the conftest.
    """
    definition = getattr(_root, name)
    marker = _autouse_marker(definition)
    if marker is not None:
        assert marker.autouse, f"conftest.{name} is not an autouse fixture, so its floor is unarmed"
        return getattr(definition, "__wrapped__", definition)
    floors = _root.FLOORS
    # A copy of the conftest loaded by path defines its own function objects, so the
    # floor is matched by its compiled code, which is equal across copies of one source.
    registered = floors.registry.get(name)
    assert (
        registered is not None and registered.__code__ == definition.__code__
    ), f"conftest.{name} is not a registered floor"
    segment = next(
        (i for i, guards in enumerate(floors.sealed_segments()) if registered in guards), None
    )
    assert segment is not None, f"conftest.{name} is in no segment, so nothing runs it"
    runner = getattr(_root, _root.FLOOR_SEGMENT_FIXTURES[segment])
    runner_marker = _autouse_marker(runner)
    assert (
        runner_marker is not None and runner_marker.autouse and runner_marker.scope == "function"
    ), f"the fixture that runs conftest.{name} is not autouse around every test"
    return definition


def _listener_thread_alive(listener: QueueListener) -> bool:
    """Whether the listener's drain thread is still running.

    ``QueueListener.stop`` joins the thread and then drops the handle, so a stopped
    listener reports ``None`` here. Checked rather than trusting the cleared slot: the
    leak this floor absorbs is the live thread and the descriptor it holds, and dropping
    the reference alone would satisfy every assertion about the slot while leaking both.
    """
    thread = getattr(listener, "_thread", None)
    return thread is not None and thread.is_alive()


class TestDynamicCredentialEnvironmentIsRestored:
    """A dynamic per-host Jira token must not leak to the next test.

    ``load_credentials`` propagates ``JIRA_TOKEN_<HEX>`` keys even though they are
    not members of the fixed ``CREDENTIAL_KEYS`` tuple, so the floor's restore has
    to recognise the dynamic shape too — a snapshot bounded to the fixed keys would
    pass over it. The restore under test is ``conftest._no_credential_env_residue``'s
    own teardown, driven directly (see ``_autouse_floor_generator``).
    """

    def test_this_test_starts_without_the_dynamic_token(self) -> None:
        """Which is only true if no earlier test on this worker leaked one."""
        assert "JIRA_TOKEN_AABBCC" not in os.environ

    @pytest.mark.parametrize("seed", range(20))
    def test_any_mix_of_credential_changes_ends_where_the_test_began(self, seed: int) -> None:
        """Generated credentials, generated changes: set, replaced, removed and added.

        Every credential the cycle inherited is back with its inherited value, every
        credential it did not inherit is gone, and a variable that is not a credential
        keeps whatever the test left in it.
        """
        from kiro_crew.config.loader import CREDENTIAL_KEYS

        rng = random.Random(seed)
        pool = [*CREDENTIAL_KEYS, "JIRA_TOKEN_0A1B", "JIRA_TOKEN_ffee", "JIRA_TOKEN_9"]
        bystander = "KIROCREW_FLOOR_PROBE_NOT_A_CREDENTIAL"
        with pytest.MonkeyPatch.context() as mp:
            for key in pool:
                mp.delenv(key, raising=False)
            mp.delenv(bystander, raising=False)
            for key in rng.sample(pool, rng.randrange(0, len(pool))):
                mp.setenv(key, f"inherited-{key}")
            inherited = {key: os.environ[key] for key in pool if key in os.environ}

            cycle = _autouse_floor_generator("_no_credential_env_residue")()
            next(cycle)
            # Through ``mp``, which is undone only after the cycle below has ended, so
            # the floor's teardown sees each of these as left behind by the test.
            for key in rng.sample(pool, rng.randrange(0, len(pool))):
                if rng.random() < 0.5:
                    mp.setenv(key, f"left-by-the-test-{key}")
                else:
                    mp.delenv(key, raising=False)
            mp.setenv(bystander, "left-by-the-test")
            with pytest.raises(StopIteration):
                next(cycle)

            assert {key: os.environ[key] for key in pool if key in os.environ} == inherited
            assert os.environ[bystander] == "left-by-the-test"

    def test_an_injected_dynamic_token_is_removed_by_the_floors_own_teardown(self) -> None:
        """One full cycle of the real fixture: snapshot while absent, inject, restore.

        A failure part-way cannot leak the token past this test: the live autouse
        instance of the same fixture wraps this test too, and its snapshot predates
        the injection.
        """
        cycle = _autouse_floor_generator("_no_credential_env_residue")()
        next(cycle)  # the floor's setup: snapshot, taken while the token is absent

        os.environ["JIRA_TOKEN_AABBCC"] = "token-from-this-test"

        with pytest.raises(StopIteration):
            next(cycle)  # the floor's teardown: the restore under test
        assert "JIRA_TOKEN_AABBCC" not in os.environ


class TestInheritedShellEnvironmentIsScrubbed:
    """The entries ``name_grant`` refuses as inherited preloads are hidden per test.

    On a RHEL-family host ``which2.sh`` puts ``BASH_FUNC_which%%`` in every login
    shell's environment, and ``name_grant``'s AMBIGUOUS_ENV refusal -- checked before
    every narrower code -- then rewrote what 79 unrelated assertions observed
    The scrub under test is ``conftest._scrub_inherited_preload_env``,
    driven directly (see ``_autouse_floor_generator``); the domain-level regression
    lives in ``test_name_grant.py::TestInheritedHostEnvironment``, but only this
    direct drive survives ``autouse=True`` being dropped or the restore half being
    lost, because it asserts the marker and both halves of one real cycle.
    """

    def test_this_test_starts_without_the_injected_entries(self) -> None:
        """True on every host: the live scrub hides even a genuinely inherited entry."""
        assert "BASH_FUNC_kcfloor%%" not in os.environ
        assert "BASH_ENV" not in os.environ

    def test_an_inherited_entry_is_scrubbed_then_restored_by_one_cycle(self) -> None:
        """One full cycle of the real fixture: inject first, so it reads as inherited.

        The fixture records its removals on the monkeypatch instance it is handed,
        so the restore under test is that instance's ``undo`` -- driven explicitly
        here, exactly as pytest drives the shared per-test instance after every
        fixture teardown. A failure part-way cannot leak the entries past this
        test: the live autouse instance of the same fixture wraps this test too,
        and its teardown sweep removes matching entries its own snapshot never saw.
        """
        mp = pytest.MonkeyPatch()
        os.environ["BASH_FUNC_kcfloor%%"] = "() { :; }"
        os.environ["BASH_ENV"] = "/etc/kc-floor-rc"
        try:
            cycle = _autouse_floor_generator("_scrub_inherited_preload_env")(mp)
            next(cycle)  # the floor's setup: the scrub under test
            assert "BASH_FUNC_kcfloor%%" not in os.environ
            assert "BASH_ENV" not in os.environ
            with pytest.raises(StopIteration):
                next(cycle)  # the floor's teardown sweep: inherited keys stay absent
            assert "BASH_FUNC_kcfloor%%" not in os.environ
            mp.undo()  # the restore under test: rides the monkeypatch undo stack
            assert os.environ.get("BASH_FUNC_kcfloor%%") == "() { :; }"
            assert os.environ.get("BASH_ENV") == "/etc/kc-floor-rc"
        finally:
            mp.undo()
            os.environ.pop("BASH_FUNC_kcfloor%%", None)
            os.environ.pop("BASH_ENV", None)

    def test_an_entry_leaked_during_a_test_is_swept_by_the_floors_own_teardown(self) -> None:
        """The sweep half: a raw write that appeared mid-test does not leak on."""
        mp = pytest.MonkeyPatch()
        try:
            cycle = _autouse_floor_generator("_scrub_inherited_preload_env")(mp)
            next(cycle)  # the floor's setup: nothing inherited, nothing recorded

            os.environ["BASH_FUNC_kcfloor%%"] = "() { leaked; }"

            with pytest.raises(StopIteration):
                next(cycle)  # the floor's teardown: the sweep under test
            assert "BASH_FUNC_kcfloor%%" not in os.environ
            mp.undo()  # no record for a raw write, so the sweep's removal stands
            assert "BASH_FUNC_kcfloor%%" not in os.environ
        finally:
            mp.undo()
            os.environ.pop("BASH_FUNC_kcfloor%%", None)


#: Another process reads the first four from a process's exec-time environment to find a
#: run's processes (``pod down``, the gateway's orphan sweep), and the floor reads
#: ``KIROCREW_SCRATCH`` when it loads, so none of them may join ``_SHELL_OVERRIDES``. A
#: test gives each the value this worker inherited, else a stand-in, so a child it starts
#: still carries the run's own identity.
_NAMES_THE_RUN_READS = (
    "KIROCREW_POD_RUN_ID",
    "KIROCREW_SPAWNED",
    "KIROCREW_SPAWN_HOME",
    "KIROCREW_SPAWN_INSTANCE",
    "KIROCREW_SCRATCH",
)


class TestTheShellsKiroCrewOverridesAreHidden:
    """An override the operator's shell exports is absent in every test, then comes back.

    ``kas_pin.pinned_version()`` reads ``KIROCREW_KAS_VERSION`` on every call and it
    outranks this host's pin, so on a host that exported it every test that lays down
    or names the pinned engine read another version and failed; each other name in
    ``_SHELL_OVERRIDES`` failed tests the same way. The clear under test is
    ``conftest._isolate_kirocrew_home``'s, driven directly (see
    ``_autouse_floor_generator``) so it also runs on CI, whose shell exports none; the
    drop when the conftest loads runs in a child that exports every name.
    """

    def test_every_exported_override_is_hidden_then_restored_by_one_cycle(
        self, request: pytest.FixtureRequest, tmp_path: Path
    ) -> None:
        floor = _autouse_floor_generator("_isolate_kirocrew_home")
        assert "KIROCREW_KAS_VERSION" in _SHELL_OVERRIDES
        mp = pytest.MonkeyPatch()
        with pytest.MonkeyPatch.context() as shell:
            for name in _SHELL_OVERRIDES:
                shell.setenv(name, f"exported-by-the-shell-{name}")
            try:
                floor(request, lambda folder: tmp_path / folder, mp)
                assert [name for name in _SHELL_OVERRIDES if name in os.environ] == []
            finally:
                mp.undo()  # the restore under test: rides the floor's undo stack
            assert {name: os.environ.get(name) for name in _SHELL_OVERRIDES} == {
                name: f"exported-by-the-shell-{name}" for name in _SHELL_OVERRIDES
            }

    def test_one_cycle_turns_the_memory_index_install_off_again(
        self, request: pytest.FixtureRequest, tmp_path: Path
    ) -> None:
        """A test that writes the switch straight into ``os.environ`` leaves it for the next.

        The drop at load runs once, so only the per-test floor sets it again.
        """
        floor = _autouse_floor_generator("_isolate_kirocrew_home")
        mp = pytest.MonkeyPatch()
        with pytest.MonkeyPatch.context() as leak:
            leak.setenv("KIROCREW_SKIP_MEMORY_INDEX_INSTALL", "0")
            try:
                floor(request, lambda folder: tmp_path / folder, mp)
                assert os.environ.get("KIROCREW_SKIP_MEMORY_INDEX_INSTALL") == "1"
            finally:
                mp.undo()

    def test_the_rootdir_conftest_drops_every_override_when_it_loads(self, tmp_path: Path) -> None:
        """A module- or session-scoped fixture is set up before the per-test clear.

        So only the drop at load keeps a gateway such a fixture starts from copying the
        shell's value. The child exports every name beside ``_NAMES_THE_RUN_READS``,
        imports the rootdir conftest, and prints the names still set, then the names a
        run reads whose value it lost. It is this module's one child. ``-B``: it imports
        this checkout, so it must not write bytecode there.
        """
        kept = {name: os.environ.get(name) or str(tmp_path / name) for name in _NAMES_THE_RUN_READS}
        probe = (
            "import sys; sys.path.insert(0, %r)\n"
            "import conftest, os\n"
            "print(' '.join(name for name in %r if name in os.environ))\n"
            "print(' '.join(name for name, value in %r.items() if os.environ.get(name) != value))\n"
            % (str(_REPO_ROOT), _SHELL_OVERRIDES, kept)
        )
        shell = {name: f"exported-by-the-shell-{name}" for name in _SHELL_OVERRIDES}
        out = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            capture_output=True,
            **UTF8_TEXT,
            cwd=str(tmp_path),
            env={**os.environ, **shell, **kept},
            timeout=default_timeout(),
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines() == ["", ""]

    def test_the_names_the_run_itself_reads_stay_set_through_one_cycle(
        self, request: pytest.FixtureRequest, tmp_path: Path
    ) -> None:
        """The per-test half of ``_NAMES_THE_RUN_READS``; the child above checks the load."""
        kept = {name: os.environ.get(name) or str(tmp_path / name) for name in _NAMES_THE_RUN_READS}
        floor = _autouse_floor_generator("_isolate_kirocrew_home")
        mp = pytest.MonkeyPatch()
        with pytest.MonkeyPatch.context() as shell:
            for name, value in kept.items():
                shell.setenv(name, value)
            try:
                floor(request, lambda folder: tmp_path / folder, mp)
                assert {name: os.environ.get(name) for name in kept} == kept
            finally:
                mp.undo()

    def test_the_engine_a_test_runs_is_this_hosts_pin(self) -> None:
        from kiro_crew.acp import kas_pin

        assert kas_pin.pinned_version() == kas_pin.host_pin_version()

    def test_a_test_can_still_set_the_kas_override_itself(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.acp import kas_pin

        monkeypatch.setenv(kas_pin.KAS_VERSION_OVERRIDE_ENV, "0.1.2")

        assert kas_pin.pinned_version() == "0.1.2"


# ── the logging record factory ─────────────────────────────────────────────


class TestTheLogRecordFactoryIsRestored:
    """``logging.setLogRecordFactory`` is ONE process-global slot, per worker.

    ``log_redaction``'s wrapper clears ``args`` and ``exc_info`` on every record created
    after it, so a test that leaves it installed reds whatever unrelated test later
    asserts on either field -- and because PR CI shards, the victim usually lands in a
    different process and the pollution is invisible until an unsharded release run.
    ``conftest._restore_log_record_factory`` is what removes the class; without a test,
    an edit to it reverts silently and the failures reappear in files that have nothing
    to do with the cause. Its teardown is driven directly (see
    ``_autouse_floor_generator``), so the proof needs no adjacent observer test.
    """

    def test_this_test_starts_with_the_stdlib_factory(self) -> None:
        """Which is only true if no earlier test on this worker left a wrapper installed."""
        assert logging.getLogRecordFactory() is logging.LogRecord

    def test_a_leaked_wrapper_is_removed_by_the_floors_own_teardown(self) -> None:
        """One full cycle of the real fixture: snapshot, install and leave installed, restore.

        The install is exactly the leak the floor absorbs in the wild — a test driving
        the real ``cli.main()`` reaches ``_setup_cli_logging``, which installs this
        wrapper and never removes it. A failure part-way cannot leak the wrapper past
        this test: the live autouse instance of the same fixture wraps this test too,
        and its snapshot predates the install.
        """
        cycle = _autouse_floor_generator("_restore_log_record_factory")()
        next(cycle)  # the floor's setup: snapshot, taken while the stdlib factory holds

        install_log_redaction([])
        assert logging.getLogRecordFactory() is not logging.LogRecord

        with pytest.raises(StopIteration):
            next(cycle)  # the floor's teardown: the restore under test
        assert logging.getLogRecordFactory() is logging.LogRecord, (
            f"the record factory is still {logging.getLogRecordFactory()!r} -- a wrapper "
            "left installed by a test would rewrite every later record on its worker"
        )

    def test_the_restore_target_is_what_the_test_inherited_not_the_stdlib(self) -> None:
        """The floor restores the INHERITED factory, so a higher-scoped installer survives.

        Pinned because it is the documented reason the floor is a fixture rather than a
        ``pytest_runtest_setup`` hookimpl: a class- or module-scoped fixture that installs
        a factory for its whole scope must not have it torn out after the first test.
        """
        sentinel_calls: list[str] = []

        def sentinel(*args: object, **kwargs: object) -> logging.LogRecord:
            sentinel_calls.append("made")
            return logging.LogRecord(*args, **kwargs)  # type: ignore[arg-type]

        before = logging.getLogRecordFactory()
        logging.setLogRecordFactory(sentinel)
        try:
            cycle = _autouse_floor_generator("_restore_log_record_factory")()
            next(cycle)  # snapshot taken while the sentinel is installed
            install_log_redaction([])
            with pytest.raises(StopIteration):
                next(cycle)
            assert logging.getLogRecordFactory() is sentinel, (
                "the floor restored past the factory this cycle inherited, so a "
                "higher-scoped installer would be torn out after its first test"
            )
        finally:
            logging.setLogRecordFactory(before)


# ── logger levels ──────────────────────────────────────────────────────────


class TestLoggerLevelsAreRestored:
    """A logger's level is PROCESS-GLOBAL, per worker, and HIERARCHICAL.

    Together those are what make this leak class so hard to attribute. ``Logger.debug``
    gates on the EFFECTIVE level, so an explicit level left on ``kiro_crew`` decides what
    every ``kiro_crew.*`` logger in the worker may emit, and it outranks the root level
    ``caplog.at_level()`` sets -- the victim gets ``caplog.text == ""``, nothing at all
    rather than the wrong text, from a test that passes alone. The suite reaches this
    through ``cli._setup_cli_logging``, which pins ``kiro_crew`` at WARNING, and which
    test modules across the suite run for real by driving ``cli.main()`` in process.

    ``conftest._restore_logger_levels`` is what removes the class; without a test, an edit
    to it reverts silently and the failures reappear in files that have nothing to do with
    the cause. Its teardown is driven directly (see ``_autouse_floor_generator``), so the
    proof needs no adjacent observer test.
    """

    def test_this_test_starts_with_an_unconfigured_kiro_crew_logger(self) -> None:
        """Which is only true if no earlier test on this worker left a level on it."""
        assert logging.getLogger("kiro_crew").level == logging.NOTSET

    def test_a_leaked_level_is_removed_by_the_floors_own_teardown(self) -> None:
        """One full cycle of the real fixture: snapshot, pin a level and leave it, restore.

        The pin is exactly the leak the floor absorbs in the wild — ``_setup_cli_logging``
        sets ``kiro_crew`` to WARNING once per process and never undoes it. A failure
        part-way cannot leak the level past this test: the live autouse instance of the
        same fixture wraps this test too, and its snapshot predates the pin.
        """
        cycle = _autouse_floor_generator("_restore_logger_levels")()
        next(cycle)  # the floor's setup: snapshot, taken while the level is NOTSET

        logging.getLogger("kiro_crew").setLevel(logging.WARNING)
        assert logging.getLogger("kiro_crew").level == logging.WARNING

        with pytest.raises(StopIteration):
            next(cycle)  # the floor's teardown: the restore under test
        level = logging.getLogger("kiro_crew").level
        assert level == logging.NOTSET, (
            f"kiro_crew is still pinned at {logging.getLevelName(level)} -- every "
            "kiro_crew.* record below that level would be dropped before it reaches "
            "the root handler caplog captures through"
        )

    def test_a_logger_created_during_the_test_is_restored_to_pristine(self) -> None:
        """The gap a plain snapshot cannot see: a logger that did not exist at setup.

        The floor restores a name missing from its "before" snapshot to the pristine
        ``(NOTSET, enabled)`` state rather than passing over it, and this is the only
        place that behaviour is exercised with a genuinely fresh name.
        """
        name = "kiro_crew._floor_probe_6351"
        assert name not in logging.Logger.manager.loggerDict

        cycle = _autouse_floor_generator("_restore_logger_levels")()
        next(cycle)  # snapshot taken while the logger does not exist

        probe = logging.getLogger(name)
        probe.setLevel(logging.CRITICAL)
        probe.disabled = True

        with pytest.raises(StopIteration):
            next(cycle)
        assert probe.level == logging.NOTSET and probe.disabled is False, (
            "a logger created mid-test kept its configuration -- the floor's "
            "missing-from-snapshot branch no longer restores to pristine"
        )

    def test_a_debug_record_from_a_kiro_crew_logger_still_reaches_caplog(self, caplog) -> None:
        """The capability the level restore exists to protect, asserted directly.

        The level assertion above pins the mechanism; this pins the OUTCOME, in the exact
        shape the victim test uses -- ``at_level`` on the root logger, a ``debug`` call on
        a ``kiro_crew.*`` child -- so a future floor that restores something subtly
        different still has to keep this working.
        """
        with caplog.at_level("DEBUG"):
            logging.getLogger("kiro_crew.slack.gateway").debug("floor canary")
        assert "floor canary" in caplog.text


# ── the CLI log queue listener ─────────────────────────────────────────────


class TestTheLogQueueListenerIsRestored:
    """``cli._LOG_QUEUE_LISTENER`` is ONE process-global slot, per worker.

    ``_setup_cli_logging`` starts a ``QueueListener`` for a LONG-LIVED command and never
    stops it -- correct in production, which does it once per process -- so every test
    that drives the real ``cli.main()`` for ``serve`` / ``gateway`` / ``chat`` leaves one
    running. The SHORT-LIVED branch then reads it: it takes the ``else`` path and does not
    touch the global, so a test asserting a short-lived verb starts no listener sees the
    PREVIOUS test's and fails on its own first line, in a file that cleans up after itself
    correctly. Two tests in ``test_cli_logging.py`` assert exactly that, and under
    ``-n auto --dist loadgroup`` whether a leaker precedes them on the worker varies run
    to run, so it surfaces as an intermittent failure rather than an ordering bug.

    ``conftest._restore_log_queue_listener`` is what removes the class; without a test, an
    edit to it reverts silently and the failures reappear as a flake. Its teardown is
    driven directly (see ``_autouse_floor_generator``), so the proof needs no adjacent
    observer test.
    """

    @pytest.fixture(autouse=True)
    def _isolated_cli_logging(self, _floor_monkeypatch):
        """Foreground mode, and remove the handlers these tests' real setup calls attach.

        Driving the real ``_setup_cli_logging`` is the point -- a test that assigned the
        global instead would pass even if the production install site moved -- but it also
        attaches a handler holding an open descriptor, and the floor under test
        deliberately does not restore handlers. Removing only what this test ADDED is what
        ``_pristine_logging`` does; the snapshotted list is never written back, because
        ``caplog`` swaps a handler on the root logger at every phase boundary and writing
        a setup-phase list back during teardown would drop the one it is capturing
        through.
        """
        _floor_monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
        loggers = (logging.getLogger(), logging.getLogger("kiro_crew"))
        saved = [(lgr, lgr.handlers[:]) for lgr in loggers]
        yield
        for lgr, handlers in saved:
            for handler in lgr.handlers[:]:
                if handler not in handlers:
                    lgr.removeHandler(handler)
                    handler.close()

    def test_this_test_starts_with_no_listener(self) -> None:
        """Which is only true if no earlier test on this worker left one running."""
        assert cli._LOG_QUEUE_LISTENER is None

    def test_a_leaked_listener_is_removed_by_the_floors_own_teardown(self) -> None:
        """One full cycle of the real fixture: snapshot, leak a listener, restore.

        The leak is produced by the real ``_setup_cli_logging`` on the real long-lived
        branch, which is exactly how it happens in the wild, so the test still fails if
        the production install site moves. A failure part-way cannot leak the listener
        past this test: the live autouse instance of the same fixture wraps this test too,
        and its snapshot predates the install.
        """
        cycle = _autouse_floor_generator("_restore_log_queue_listener")()
        next(cycle)  # the floor's setup: snapshot, taken while the slot is empty

        cli._setup_cli_logging("gateway", 1)
        leaked = cli._LOG_QUEUE_LISTENER
        assert leaked is not None, "the long-lived branch no longer starts a listener"

        with pytest.raises(StopIteration):
            next(cycle)  # the floor's teardown: the restore under test
        assert cli._LOG_QUEUE_LISTENER is None, (
            f"the slot still holds {cli._LOG_QUEUE_LISTENER!r} -- the next test to run "
            "_setup_cli_logging for a SHORT-LIVED command would read this listener and "
            "fail asserting it started none"
        )
        assert not _listener_thread_alive(leaked), (
            "the listener object was dropped but its thread is still running -- it holds "
            "the file handler's descriptor open on a gateway.log under a tmp_path the "
            "next test deletes"
        )

    def test_the_restore_target_is_what_the_test_inherited(self, monkeypatch) -> None:
        """The floor restores the INHERITED listener, so a higher-scoped installer survives.

        Same reason the record-factory floor restores to its snapshot: a class- or
        module-scoped fixture that starts a listener for its whole scope must not have it
        torn out after the first test.
        """
        sentinel = QueueListener(queue.SimpleQueue())
        monkeypatch.setattr(cli, "_LOG_QUEUE_LISTENER", sentinel)

        cycle = _autouse_floor_generator("_restore_log_queue_listener")()
        next(cycle)  # snapshot taken while the sentinel holds the slot

        cli._setup_cli_logging("gateway", 1)
        assert cli._LOG_QUEUE_LISTENER is not sentinel

        with pytest.raises(StopIteration):
            next(cycle)
        assert cli._LOG_QUEUE_LISTENER is sentinel, (
            "the floor restored past the listener this cycle inherited, so a "
            "higher-scoped installer would be torn out after its first test"
        )

    def test_a_short_lived_command_leaves_the_slot_alone(self, monkeypatch) -> None:
        """The production behaviour the floor exists to accommodate, pinned at source.

        ``_setup_cli_logging`` deliberately does not clear the global on the short-lived
        branch -- a listener a long-lived command started genuinely still exists -- which
        is why the leak is absorbed in the test seam rather than by clearing it there. If
        this ever changes, the floor becomes redundant rather than wrong, and this test is
        what says so.
        """
        sentinel = QueueListener(queue.SimpleQueue())
        monkeypatch.setattr(cli, "_LOG_QUEUE_LISTENER", sentinel)

        cli._setup_cli_logging("status", 1)

        assert cli._LOG_QUEUE_LISTENER is sentinel


# ── the CLI's gateway.log append handlers ─────────────────────────────────────


def test_the_file_handler_a_short_lived_command_attached_comes_off_and_nothing_else(
    monkeypatch, tmp_path
) -> None:
    """``conftest._restore_cli_log_file_handlers``, one cycle of the real floor.

    The handler comes from the real ``_setup_cli_logging``, as in the wild. Left on
    ``kiro_crew`` it writes into a ``tmp_path`` deleted after the test, and every later
    ``kiro_crew`` record prints ``--- Logging error ---`` to stderr.
    """
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    kc = logging.getLogger("kiro_crew")
    inherited = cli_log_files._AppendOnlyLogFileHandler(tmp_path / "inherited.log")
    added_by_hand = logging.NullHandler()
    kc.addHandler(inherited)
    try:
        cycle = _autouse_floor_generator("_restore_cli_log_file_handlers")()
        next(cycle)  # the floor's setup: snapshot, taken with ``inherited`` attached

        cli._setup_cli_logging("status", 1)
        kc.addHandler(added_by_hand)
        [attached] = [
            h
            for h in kc.handlers
            if isinstance(h, cli_log_files._AppendOnlyLogFileHandler) and h is not inherited
        ]

        with pytest.raises(StopIteration):
            next(cycle)  # the floor's teardown: the removal under test
        assert attached not in kc.handlers, "the test's gateway.log handler is still attached"
        assert inherited in kc.handlers, "a handler the test inherited was taken off"
        assert added_by_hand in kc.handlers, "a handler of another class was taken off"
    finally:
        for handler in (inherited, added_by_hand):
            kc.removeHandler(handler)
            handler.close()


class TestCliProcessEnvironmentIsRestored:
    """CLI startup may mutate this call, not the next test's environment."""

    @pytest.mark.parametrize(
        "initial",
        [
            pytest.param(None, id="absent"),
            pytest.param(
                ("outer-active", "outer-tier", "0", "latin-1:strict"),
                id="non-default",
            ),
            pytest.param(("", "", "", ""), id="empty"),
        ],
    )
    def test_real_cli_mutations_are_restored_exactly(self, initial, monkeypatch, tmp_path):
        names = (
            "KIROCREW_SANDBOX_ACTIVE",
            "KIROCREW_SANDBOX_LEVEL",
            "PYTHONUTF8",
            "PYTHONIOENCODING",
        )
        for index, name in enumerate(names):
            # Record an undo even for absent keys, so a failed assertion cannot
            # leak the deliberately mutated process environment.
            monkeypatch.setenv(name, "test-sentinel")
            if initial is None:
                monkeypatch.delenv(name)
            else:
                monkeypatch.setenv(name, initial[index])
        before = {name: os.environ.get(name) for name in names}

        # On Windows the real initializer also reconfigures stdout/stderr. Give it
        # test-owned streams so that side effect is observed without changing
        # pytest's capture streams for later tests.
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
        stderr = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
        monkeypatch.setattr(sys, "stdout", stdout)
        monkeypatch.setattr(sys, "stderr", stderr)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr(sys, "argv", ["kirocrew", "--help"])

        definition = _root._floor_monkeypatch
        cycle = getattr(definition, "__wrapped__", definition)()
        next(cycle)
        try:
            with pytest.raises(SystemExit) as exit_info:
                cli.main()
            assert exit_info.value.code == 0
            assert "KIROCREW_SANDBOX_ACTIVE" not in os.environ
            assert "KIROCREW_SANDBOX_LEVEL" not in os.environ
            assert os.environ["PYTHONUTF8"] == "1"
            assert os.environ["PYTHONIOENCODING"] == "utf-8:backslashreplace"
            expected_errors = "backslashreplace" if cli.platform_compat.IS_WINDOWS else "strict"
            assert stdout.errors == expected_errors
            assert stderr.errors == expected_errors
        finally:
            cycle.close()

        assert {name: os.environ.get(name) for name in names} == before


class TestTheHooksDispatcherIsRestored:
    """``hooks_integration._lifecycle_dispatcher`` goes back after every test.

    ``init_hooks_system`` -- reached by every test that builds the real dashboard app --
    assigns the process-wide dispatcher (and the route registry beside it) and nothing
    in production clears them: a gateway sets them once. In a worker the LAST such test's
    dispatcher, with whatever it passed as ``cron_service`` (routinely a ``MagicMock``),
    therefore reaches every later test; the trust-revoke teardown awaits that mock's
    cron store and answers 409 ``teardown_incomplete``. Seven to nine of
    ``test_trusted_apps_api.py``'s revoke tests were red in every round of a five-run
    hygiene sweep with exactly that body, all green alone.

    ``conftest._restore_hooks_integration_globals`` is what removes the class; without a
    test, an edit to it reverts silently. Its teardown is driven directly (see
    ``_autouse_floor_generator``), so the proof needs no adjacent observer test.
    """

    @staticmethod
    def _hi():
        from kiro_crew.apps import hooks_integration

        return hooks_integration

    def test_this_test_starts_with_no_dispatcher(self) -> None:
        """Which is only true if no earlier test on this worker left one behind."""
        assert self._hi()._lifecycle_dispatcher is None

    def test_a_leaked_dispatcher_is_removed_by_the_floors_own_teardown(self) -> None:
        """One full cycle of the real fixture: snapshot, leak through the real installer, restore.

        The leak is produced by the real ``init_hooks_system`` on a bare aiohttp app with a
        ``MagicMock`` cron service -- exactly how ~170 dashboard tests produce it -- so
        this still fails if the production install site moves. A failure part-way cannot
        leak past this test: the live autouse instance of the same fixture wraps it too.
        """
        from unittest.mock import MagicMock

        from aiohttp import web

        hi = self._hi()
        cycle = _autouse_floor_generator("_restore_hooks_integration_globals")()
        next(cycle)  # snapshot, taken while both slots are empty

        hi.init_hooks_system(web.Application(), cron_service=MagicMock())
        leaked = hi._lifecycle_dispatcher
        assert leaked is not None, "init_hooks_system no longer installs the dispatcher"
        assert hi._route_registry is not None

        with pytest.raises(StopIteration):
            next(cycle)  # the restore under test
        assert hi._lifecycle_dispatcher is None, (
            f"the slot still holds {hi._lifecycle_dispatcher!r} -- the next revoke test on "
            "this worker would await its MagicMock cron store and answer 409"
        )
        assert hi._route_registry is None

    def test_the_restore_target_is_what_the_test_inherited(self, monkeypatch) -> None:
        """The floor restores the INHERITED dispatcher, so a higher-scoped installer survives."""
        from unittest.mock import MagicMock

        from aiohttp import web

        hi = self._hi()
        sentinel = object()
        monkeypatch.setattr(hi, "_lifecycle_dispatcher", sentinel)
        monkeypatch.setattr(hi, "_route_registry", None)

        cycle = _autouse_floor_generator("_restore_hooks_integration_globals")()
        next(cycle)  # snapshot taken while the sentinel holds the slot

        hi.init_hooks_system(web.Application(), cron_service=MagicMock())
        assert hi._lifecycle_dispatcher is not sentinel

        with pytest.raises(StopIteration):
            next(cycle)
        assert hi._lifecycle_dispatcher is sentinel, (
            "the floor restored past the dispatcher this cycle inherited, so a "
            "higher-scoped installer would be torn out after its first test"
        )


class TestBootWiredGlobalsGoBack:
    """``DashboardState.__init__`` wires three module globals that pin the state.

    The share-tree reader, the parent-project resolver and the decisions runner factory
    each close over the state or its ``sessions``. A gateway sets them once; in a worker
    the last test's state, with every ``MagicMock`` call it recorded, lived until the next
    test built one (~300 MiB after the 2,000-slot scale tests).
    ``conftest._restore_boot_wired_globals`` puts them back; driven directly here.
    """

    @staticmethod
    def _values() -> list[object]:
        from kiro_crew import subagent
        from kiro_crew.acp import chat_runtime_sharing
        from kiro_crew.decisions import impl_llm

        return [
            chat_runtime_sharing._tree_placement_reader,
            subagent._parent_project_resolver,
            impl_llm._runner_factory,
        ]

    def test_a_state_built_in_the_cycle_leaves_the_inherited_values(
        self, tmp_path, monkeypatch
    ) -> None:
        from unittest.mock import MagicMock

        from chat_runner_coverage_helpers import _state

        from kiro_crew import subagent
        from kiro_crew.acp import chat_runtime_sharing
        from kiro_crew.decisions import impl_llm

        inherited = object()
        monkeypatch.setattr(chat_runtime_sharing, "_tree_placement_reader", inherited)
        monkeypatch.setattr(subagent, "_parent_project_resolver", inherited)
        monkeypatch.setattr(impl_llm, "_runner_factory", inherited)

        cycle = _autouse_floor_generator("_restore_boot_wired_globals")()
        next(cycle)  # snapshot, taken while the sentinel holds every slot

        # A sub-agent manager is what makes the state wire the parent-project resolver.
        _state(tmp_path, subagents=MagicMock())
        assert all(value is not inherited for value in self._values()), (
            "DashboardState no longer wires one of these seams; drop it from " "_BOOT_WIRED_GLOBALS"
        )

        with pytest.raises(StopIteration):
            next(cycle)  # the restore under test
        assert self._values() == [inherited] * 3

    def test_the_resolver_lives_on_the_facade_not_on_its_part(self, tmp_path) -> None:
        """Pins WHICH module the floor must restore for the parent-project resolver.

        ``_facade_compose`` rebinds the composed functions onto ``kiro_crew.subagent``, so
        the setter's ``global`` statement writes the facade's dict, and the part module's
        own copy is never assigned. Restoring the part would restore nothing.
        """
        from unittest.mock import MagicMock

        from chat_runner_coverage_helpers import _state

        from kiro_crew import subagent
        from kiro_crew.subagent_parts import agent_policy

        assert subagent.set_parent_project_resolver.__globals__ is vars(subagent)
        assert subagent.parent_project_dirs.__globals__ is vars(subagent)

        part_before = agent_policy._parent_project_resolver
        _state(tmp_path, subagents=MagicMock())

        assert subagent._parent_project_resolver is not None
        assert agent_policy._parent_project_resolver is part_before

    def test_the_relay_ingress_still_goes_back(self, monkeypatch) -> None:
        from kiro_crew.dashboard.kiro_relay import ingress as relay_ingress

        monkeypatch.setattr(relay_ingress, "_published_ingress", None)
        cycle = _autouse_floor_generator("_restore_boot_wired_globals")()
        next(cycle)
        relay_ingress._published_ingress = object()

        with pytest.raises(StopIteration):
            next(cycle)
        assert relay_ingress._published_ingress is None


# ── the adoption pin table's caches are re-filled after a test changes them ──


class TestTheAdoptionPinCachesAreRefilled:
    """``conftest._clear_adoption_pin_caches``, driven for real cycles.

    ``install_pins`` repoints the pin table and clears ``load_adoption_pins`` at setup
    only, so after its ``monkeypatch`` undo the cache still holds the fixture table and
    the next test on the worker reads it in place of the shipped one. The floor re-fills
    a cache the test changed from the shipped table and leaves an untouched one alone, so
    a later test that patches ``Path.read_text`` for the whole process still reads the
    table from the cache. Each test drives the floor's own cycles (see
    ``_autouse_floor_generator``), so the proof does not depend on which test xdist or
    the shard split runs next.
    """

    #: A frozen ``agentTools`` block for the fixture app, as a deleted copy's row holds one.
    _BLOCK = {
        "route": "agent-tools",
        "tools": [
            {
                "name": "fixture_former_note",
                "description": "Post one note to an item.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"item_id": {"type": "string", "maxLength": 64}},
                    "required": ["item_id"],
                },
            }
        ],
    }

    @staticmethod
    def _caches():
        from kiro_crew.apps import app_agent_tools
        from kiro_crew.apps import builtin_adoption_pins as pins_mod

        return pins_mod.load_adoption_pins, app_agent_tools.shipped_tools

    @pytest.fixture
    def shipped_table(self, monkeypatch):
        """Both caches warm with the shipped table, and that table parsed afresh."""
        from builtin_adoption_helpers import NAME

        from kiro_crew.apps import app_agent_tools
        from kiro_crew.apps import builtin_adoption_pins as pins_mod

        # Every read here takes the shipped file, whatever this worker's env holds.
        monkeypatch.delenv(pins_mod.HARNESS_PINS_ENV, raising=False)
        # No wheel copy is read, so the deny universe holds only what pin rows froze.
        monkeypatch.setattr(app_agent_tools, "_shipped_first_party_roots", lambda: {})
        shipped = Path(pins_mod.__file__).resolve().with_name("adoption-pins.json")
        table = pins_mod.parse_adoption_pins(json.loads(shipped.read_text(encoding="utf-8")))
        assert NAME not in table, "the fixture table must differ from the shipped one"
        for cached in self._caches():
            cached.cache_clear()
            cached()
        return table

    def _repointing_test(self, tmp_path) -> None:
        """A repointing test's body: a fixture table both caches read, then its undo."""
        from builtin_adoption_helpers import NAME, install_pins, pin_row

        load, tools = self._caches()
        frozen = {"permissions": {}, "grants": {}, "agentTools": self._BLOCK}
        row = pin_row("a" * 40, "b" * 64, "c" * 64, deletedCopy=frozen)
        with pytest.MonkeyPatch.context() as test_monkeypatch:
            install_pins(test_monkeypatch, tmp_path / "adoption-pins.json", [row])
            tools.cache_clear()
            assert set(load()) == {NAME}
            assert {tool.app for tool in tools()} == {NAME}
        # The undo put the shipped path back, and both caches still answer from the
        # fixture table: what the next test would read without the floor.
        assert set(load()) == {NAME}, "not cached, so drop this floor"
        assert {tool.app for tool in tools()} == {NAME}

    def _assert_warm_with(self, table) -> None:
        """Both caches answer from *table* as hits, with no read of their own."""
        load, tools = self._caches()
        misses = [cached.cache_info().misses for cached in (load, tools)]
        assert load() == table
        assert tools() == tools.__wrapped__()
        assert [cached.cache_info().misses for cached in (load, tools)] == misses, "a read"

    def test_a_repointing_test_leaves_both_caches_warm_with_the_shipped_table(
        self, tmp_path, shipped_table
    ) -> None:
        cycle = _autouse_floor_generator("_clear_adoption_pin_caches")()
        next(cycle)
        self._repointing_test(tmp_path)
        with pytest.raises(StopIteration):
            next(cycle)  # the re-fill under test
        self._assert_warm_with(shipped_table)

    def test_a_test_that_never_touched_the_caches_costs_no_clear_and_no_read(
        self, shipped_table
    ) -> None:
        caches = self._caches()
        held = [cached() for cached in caches]
        misses = [cached.cache_info().misses for cached in caches]

        cycle = _autouse_floor_generator("_clear_adoption_pin_caches")()
        next(cycle)
        with pytest.raises(StopIteration):
            next(cycle)
        # A clear zeroes the counters and a read is a miss, so either would show here.
        assert [cached.cache_info().misses for cached in caches] == misses
        assert all(cached() is before for cached, before in zip(caches, held))

    def test_a_later_test_patching_read_text_reads_the_table_from_the_cache(
        self, tmp_path, shipped_table
    ) -> None:
        """The class a cold re-fill caused: a read inside a test that patches ``Path``."""
        from unittest.mock import patch

        repointing = _autouse_floor_generator("_clear_adoption_pin_caches")()
        next(repointing)
        self._repointing_test(tmp_path)
        with pytest.raises(StopIteration):
            next(repointing)

        later = _autouse_floor_generator("_clear_adoption_pin_caches")()
        next(later)
        with patch.object(Path, "read_text", side_effect=AssertionError("read the table")):
            self._assert_warm_with(shipped_table)
        with pytest.raises(StopIteration):
            next(later)

    def test_a_fixture_rows_frozen_host_grants_do_not_outlive_its_test(
        self, tmp_path, shipped_table
    ) -> None:
        """The frozen host grants are read from the table once per process: without the
        floor, a fixture row's relay refusal would answer for every later test."""
        from builtin_adoption_helpers import NAME, install_pins, pin_row

        from kiro_crew.apps import builtin_host_grants as grants_mod

        grants_mod._read_frozen_host_grants.cache_clear()
        shipped = grants_mod.frozen_host_grants()
        mint = f"/apps/{NAME}/api/mint"
        frozen = {
            "permissions": {},
            "grants": {},
            "hostGrants": {"app": NAME, "relay_credential_paths": [mint]},
        }
        row = pin_row("a" * 40, "b" * 64, "c" * 64, deletedCopy=frozen)
        cycle = _autouse_floor_generator("_clear_adoption_pin_caches")()
        next(cycle)
        with pytest.MonkeyPatch.context() as test_monkeypatch:
            install_pins(test_monkeypatch, tmp_path / "adoption-pins.json", [row])
            grants_mod._read_frozen_host_grants.cache_clear()
            assert [g.app for g in grants_mod.frozen_host_grants()] == [NAME]
        assert mint in grants_mod.relay_credential_paths(), "not cached, so drop this entry"
        with pytest.raises(StopIteration):
            next(cycle)  # the re-fill under test
        assert grants_mod.frozen_host_grants() == shipped
        assert mint not in grants_mod.relay_credential_paths()


# ── the skills loaders a test opens are closed at its teardown ────────────


def _skills_loader(tmp_path, name: str):
    from kiro_crew.skills import SkillsLoader

    return SkillsLoader(skills_path=tmp_path / name, install_builtins=False)


class TestSkillsLoadersATestOpensAreClosed:
    """``conftest._close_skills_loaders_the_test_opened``, driven for one real cycle.

    Every loader holds an open SQLite connection (three descriptors). Left to the cyclic
    collector they pile up per xdist worker until a host with ``ulimit -n 256`` (the
    macOS default) fails every later test with ``EMFILE``.
    """

    def test_a_loader_built_during_the_test_is_closed_with_its_index(self, tmp_path) -> None:
        cycle = _autouse_floor_generator("_close_skills_loaders_the_test_opened")(None, None)
        next(cycle)
        loader = _skills_loader(tmp_path, "skills")
        index = loader._search_index
        assert not loader._closed

        with pytest.raises(StopIteration):
            next(cycle)
        assert loader._closed
        assert index is None or index._conn is None

    def test_a_loader_alive_before_the_test_stays_open(self, tmp_path, opened) -> None:
        shared = opened(_skills_loader(tmp_path, "shared"))
        cycle = _autouse_floor_generator("_close_skills_loaders_the_test_opened")(None, None)
        next(cycle)

        with pytest.raises(StopIteration):
            next(cycle)
        assert not shared._closed

    def test_the_index_of_a_loader_dropped_before_teardown_is_closed(self, tmp_path) -> None:
        cycle = _autouse_floor_generator("_close_skills_loaders_the_test_opened")(None, None)
        next(cycle)
        loader = _skills_loader(tmp_path, "skills")
        index = loader._search_index
        assert index is not None and index._db() is not None
        del loader

        with pytest.raises(StopIteration):
            next(cycle)
        assert index._conn is None


# ── a truststore injection into ssl is lifted before every test ────────────


def _setup_floor(name: str):
    """The plain function the rootdir conftest's ``pytest_runtest_setup`` calls as *name*.

    Asserts the call is still there: the floor's guarantee is that it runs before every
    test's fixtures, and one dropped from the hook would still pass a direct call.
    """
    assert (
        name in _root.pytest_runtest_setup.__code__.co_names
    ), f"conftest.pytest_runtest_setup does not call {name}, so nothing runs it before a test"
    return getattr(_root, name)


class TestATruststoreInjectionIsLifted:
    """A botocore client built after a truststore injection must not recurse.

    The order a macOS worker reaches when a file importing ``boto3`` is collected before
    one importing the CLI, run on any platform: ``botocore.httpsession`` keeps the
    ``SSLContext`` it bound at import, the CLI's TLS prelude then injects truststore, and
    the next botocore context is a standard-library instance whose ``options`` setter
    finds truststore's subclass under ``ssl.SSLContext`` and calls itself. The fake
    ``truststore`` injects the way 0.10.4 does on CPython, a subclass of the standard
    library's class set on ``ssl`` and on ``urllib3.util.ssl_``, and pinning botocore's
    binding to the standard library's class stands for an import that ran before the
    injection.
    """

    def test_a_botocore_context_bound_before_the_injection_builds_after_the_lift(
        self, monkeypatch
    ) -> None:
        httpsession = pytest.importorskip("botocore.httpsession")
        urllib3_ssl = pytest.importorskip("urllib3.util.ssl_")
        lift = _setup_floor("_lift_truststore_injection")
        stdlib = ssl.SSLContext
        assert stdlib.__module__ == "ssl", f"this test started on an injected {stdlib!r}"

        class _Injected(stdlib):
            pass

        def _bind(cls: type) -> None:
            monkeypatch.setattr(ssl, "SSLContext", cls)
            monkeypatch.setattr("urllib3.util.ssl_.SSLContext", cls)

        truststore = SimpleNamespace(
            SSLContext=_Injected,
            inject_into_ssl=lambda: _bind(_Injected),
            extract_from_ssl=lambda: _bind(stdlib),
        )
        monkeypatch.setitem(sys.modules, "truststore", truststore)
        monkeypatch.setattr(httpsession, "SSLContext", stdlib)
        truststore.inject_into_ssl()
        with pytest.raises(RecursionError):
            httpsession.create_urllib3_context()

        lift()

        assert ssl.SSLContext is stdlib
        assert urllib3_ssl.SSLContext is stdlib
        context = httpsession.create_urllib3_context()
        assert type(context) is stdlib
        assert context.options & ssl.OP_NO_COMPRESSION, "the options setter did not run"
