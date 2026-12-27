"""Per-test resets of process-global ``kiro_crew`` sandbox probe and hooks-seal state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import contextlib
import sys
import time
from collections.abc import Iterator

from conftest_guards import per_test_guard


@per_test_guard
def _forget_sandbox_exec_failure():
    """Forget why the last ``sandbox-exec`` probe failed.

    ``sandbox_probe._probe_sandbox_exec`` keeps that reason in a module global for
    ``detect_backend`` to report, so a test that drives a failing probe would hand
    its reason to a later darwin ``detect_backend`` test on the same worker.
    """

    def clear():
        module = sys.modules.get("kiro_crew.sandbox_probe")
        if module is not None:
            module._last_sandbox_exec_failure = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_unsealed_spawn_carried_over(request, _floor_monkeypatch):
    """Start every test as a fresh process with no child noted as started outside the
    seal, in memory or on disk, so an earlier test's ``off`` spawn cannot unseal it."""
    from kiro_crew import sandbox_wrap

    record = request.getfixturevalue("_isolation_dirs")("seal") / ".sandbox-unsealed"
    _floor_monkeypatch.setattr(sandbox_wrap, "_unsealed_spawn", False, raising=False)
    _floor_monkeypatch.setattr(sandbox_wrap, "_seal_began", time.time(), raising=False)
    _floor_monkeypatch.setattr(sandbox_wrap, "_seal_record", lambda: record, raising=False)


@per_test_guard
def _forget_hook_link_warnings(_floor_monkeypatch):
    """Start and end each test with no hooks folder warning already logged.

    ``sandbox_seals._LINK_WARNED`` holds the link warnings this process wrote at
    WARNING, so a link an earlier test on the same worker warned about would turn this
    test's record into DEBUG. Read with ``getattr`` so a tree without the record
    (``prove.py``'s revert of the fix) still runs its tests. No test inherits the
    rejected ``agent.kiro_hooks_dir`` warning fingerprint either.
    """
    # Only a module some test already loaded holds a fingerprint; a fresh import starts
    # empty, so the floor does not load the hooks module for every test.
    kiro_hooks = sys.modules.get("kiro_crew.agent_materialization.kiro_hooks")
    if kiro_hooks is not None:
        _floor_monkeypatch.setattr(
            kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIR", None, raising=False
        )

    def clear():
        warned = getattr(sys.modules.get("kiro_crew.sandbox_seals"), "_LINK_WARNED", None)
        if warned is not None:
            warned.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_slice_memory_high_restore():
    """Start each test with no slice ``MemoryHigh`` restore logged yet.

    ``sandbox_slice._SLICE_MEMHIGH_RESTORED`` makes the sampler's second restore log
    at INFO; left set by an earlier test, a later one's first restore would too.
    """
    slice_module = sys.modules.get("kiro_crew.sandbox_slice")
    if slice_module is not None:
        slice_module._SLICE_MEMHIGH_RESTORED = False
    yield


@per_test_guard
def _forget_slice_reclaim_episode():
    """Start each test with no slice page-cache reclaim run or skip logged yet.

    ``sandbox_slice_reclaim._SLICE_RECLAIM_LAST_AT`` holds when the last reclaim ran,
    and the next one waits out the minimum interval from it, so a reclaim an earlier
    test drove would hold off a later one's first. ``_SLICE_RECLAIM_SKIP_LOGGED``
    logs each skip reason once per process, so a later test would miss its first log.
    """

    def clear():
        reclaim = sys.modules.get("kiro_crew.sandbox_slice_reclaim")
        if reclaim is not None:
            reclaim._SLICE_RECLAIM_LAST_AT = None
            reclaim._SLICE_RECLAIM_SKIP_LOGGED.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_first_policy_reads():
    """Start and end each test with no policy file name's first plan recorded, and no
    line about a moved store logged.

    ``sandbox_moved_stores._FIRST_REACHED`` keeps, for the process, the walk each policy
    file name took to its file at the first plan that saw it, so a name an earlier test on
    the same worker planned with would keep that test's walk. Read with ``getattr`` so a
    tree without the record (``prove.py``'s revert of the fix) still runs its tests.
    ``_NOTED`` keeps what is already logged, which would silence a later test's line.
    """

    def clear():
        module = sys.modules.get("kiro_crew.sandbox_moved_stores")
        for record in ("_FIRST_REACHED", "_NOTED"):
            kept = getattr(module, record, None)
            if kept is not None:
                kept.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _pin_scope_oom_policy_answer():
    """Start and end each test with the scope ``OOMPolicy=`` probe answered "no".

    The answer is process state the gateway fills once. Left unanswered (None), the
    next ``cgroup_scope_argv`` starts a thread that runs a real ``systemd-run``; left
    at another test's True, a later test's argv would carry a property it did not ask
    for. A test of the probe sets the value it needs with ``monkeypatch``.
    """
    import kiro_crew.sandbox as sb

    def pin():
        sb._SCOPE_OOM_POLICY_OK = False
        sb._SCOPE_OOM_POLICY_PROBED_AT = None

    pin()
    try:
        yield
    finally:
        pin()


@contextlib.contextmanager
def no_host_tmux_socket_dir() -> Iterator[None]:
    """Plan sandboxes as if the tmux socket directory could not be made, while it is held.

    The live plan host and ``sandbox_exec_argv`` make ``/tmp/kirocrew-<uid>`` on every
    namespace and Seatbelt spawn, so a test or a collection probe that builds a launcher
    or a Seatbelt argv would make it on the real host. It starts and ends with the
    process not yet warned about the directory and with no spare directory picked.
    """
    try:
        import kiro_crew.sandbox_tmux as sandbox_tmux
    except ImportError:  # prove.py runs the suite against the base, which has no helper
        yield
        return
    real = sandbox_tmux._tmux_socket_dir
    sandbox_tmux._tmux_socket_dir = lambda uid, base="/tmp": ""
    sandbox_tmux._tmux_socket_dir_warned = False
    sandbox_tmux._tmux_spare_dir = ""
    try:
        yield
    finally:
        sandbox_tmux._tmux_socket_dir = real
        sandbox_tmux._tmux_socket_dir_warned = False
        sandbox_tmux._tmux_spare_dir = ""


@per_test_guard
def _hide_host_session_bus_from_plans():
    """Plan every test's sandbox as if this host had no session bus or user manager.

    The live plan host lists the real ``/run/user/<uid>`` endpoints it finds, and the
    tests that replay a plan's mounts against a model of the filesystem move each
    target aside, so a developer's real session bus socket would be renamed. The gh
    keyring hand-off would read the developer's real keyring the same way, and the
    tmux socket directory would be made on the host (``no_host_tmux_socket_dir``). A
    test of any of them calls the function it imported directly.
    """
    import kiro_crew.gh_keyring_handoff as gh_keyring_handoff
    import kiro_crew.sandbox as sandbox

    real_endpoints = sandbox._session_service_endpoints
    real_keyring = gh_keyring_handoff._keyring_token
    # Through the facade: the plan in ``sandbox_argv`` reads its own binding of the name.
    sandbox._session_service_endpoints = lambda uid, environ: ((), ())
    gh_keyring_handoff._keyring_token = lambda host, environ: ""
    try:
        with no_host_tmux_socket_dir():
            yield
    finally:
        sandbox._session_service_endpoints = real_endpoints
        gh_keyring_handoff._keyring_token = real_keyring
