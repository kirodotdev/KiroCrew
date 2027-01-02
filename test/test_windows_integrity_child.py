import ctypes
import itertools
import os
import secrets
import sys
import types

import pytest

if os.name != "nt":
    pytest.skip("integrity levels and AppContainers exist only on Windows", allow_module_level=True)

import _winapi  # noqa: E402
import windows_integrity_child as wic  # noqa: E402
import windows_integrity_probe as ops  # noqa: E402

from kiro_crew import sandbox_windows_launcher as launcher  # noqa: E402
from kiro_crew.mcp_gateway import transport  # noqa: E402

pytestmark = [
    pytest.mark.timeout(180),
    pytest.mark.xdist_group(name="windows_integrity_children"),
]

READ_WRITE = ops.GENERIC_READ | ops.GENERIC_WRITE
BELOW_MEDIUM = ("low", "untrusted", "appcontainer", "restricted")
FORBIDDEN_PROCESS_RIGHTS = {
    "PROCESS_VM_READ": ops.PROCESS_VM_READ,
    "PROCESS_VM_WRITE": ops.PROCESS_VM_WRITE,
    "PROCESS_VM_OPERATION": ops.PROCESS_VM_OPERATION,
    "PROCESS_CREATE_THREAD": ops.PROCESS_CREATE_THREAD,
    "PROCESS_DUP_HANDLE": ops.PROCESS_DUP_HANDLE,
    "PROCESS_CREATE_PROCESS": ops.PROCESS_CREATE_PROCESS,
    "PROCESS_TERMINATE": ops.PROCESS_TERMINATE,
    "WRITE_DAC": ops.WRITE_DAC,
    "WRITE_OWNER": ops.WRITE_OWNER,
}
FORBIDDEN_THREAD_RIGHTS = {
    "THREAD_TERMINATE": ops.THREAD_TERMINATE,
    "THREAD_SET_CONTEXT": ops.THREAD_SET_CONTEXT,
    "THREAD_SUSPEND_RESUME": ops.THREAD_SUSPEND_RESUME,
    "WRITE_DAC": ops.WRITE_DAC,
}


@pytest.fixture(scope="module")
def owner_only_pipe():
    handles = []

    def make():
        name = rf"\\.\pipe\kirocrew-test-{secrets.token_hex(16)}"
        handles.append(transport._create_server_pipe(name, True))
        return name

    yield make
    for handle in handles:
        _winapi.CloseHandle(handle)


@pytest.fixture(scope="module")
def measured(owner_only_pipe):
    results = {}

    def measure(kind):
        if kind not in results:
            accesses = (READ_WRITE,) if kind == "caller" else (READ_WRITE, ops.GENERIC_WRITE)
            steps = [{"op": "whoami"}] + [
                {"op": "open_pipe", "name": owner_only_pipe(), "access": access}
                for access in accesses
            ]
            facts, *opened = wic.probe(kind, steps)
            results[kind] = facts, opened
        return results[kind]

    return measure


CALLER = ops.whoami()
EXPECTED_LEVEL = {
    "caller": (CALLER["rid"], False, False),
    "low": (wic.LOW_RID, False, False),
    "untrusted": (wic.UNTRUSTED_RID, False, False),
    "appcontainer": (wic.LOW_RID, True, False),
    "restricted": (wic.LOW_RID, False, True),
}
SYSTEM_CALLER = pytest.mark.skipif(
    CALLER.get("user") == "S-1-5-18",
    reason="for a SYSTEM caller the 5.8 descriptor's SYSTEM ACE is the user's own",
)


APP_CONTAINER_OPT_IN = "KIROCREW_APPCONTAINER_TESTS"


def _app_container_cases_opted_in():
    return os.environ.get(APP_CONTAINER_OPT_IN) == "1"


def _skip_a_blocked_app_container(kind):
    if kind != "appcontainer":
        return
    if not _app_container_cases_opted_in():
        pytest.skip(
            f"creates an AppContainer profile in the caller's account; set {APP_CONTAINER_OPT_IN}=1"
        )
    if blocked := wic.appcontainer_blocked():
        pytest.skip(blocked)


@pytest.mark.parametrize(
    ("github_actions", "opt_in", "checked"),
    [
        (None, None, False),
        ("false", "0", False),
        ("true", None, False),
        ("true", "0", False),
        (None, "true", False),
        (None, "1", True),
        ("false", "1", True),
        ("true", "1", True),
    ],
)
def test_an_app_container_case_checks_its_host_only_when_opted_in(
    monkeypatch, github_actions, opt_in, checked
):
    for name, value in (("GITHUB_ACTIONS", github_actions), (APP_CONTAINER_OPT_IN, opt_in)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    calls = []
    monkeypatch.setattr(wic, "appcontainer_blocked", lambda: calls.append(1) or "blocked here")

    with pytest.raises(
        pytest.skip.Exception, match="blocked here" if checked else APP_CONTAINER_OPT_IN
    ):
        _skip_a_blocked_app_container("appcontainer")
    try:
        _skip_a_blocked_app_container("low")
    except pytest.skip.Exception as skipped:
        pytest.fail(f"a low case skipped: {skipped}")

    assert calls == ([1] if checked else [])


@pytest.mark.parametrize(
    ("sddl", "granted"),
    [
        ("D:AI(A;ID;0x1200a9;;;AC)(A;ID;FA;;;BA)", True),
        ("D:(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)", False),
        ("D:(D;;FA;;;AC)(A;;FA;;;BA)", False),
        ("D:(A;OICIIO;GXGR;;;AC)", False),
        ("D:(A;CIOI;0x1200a9;;;AC)", True),
        ("D:(OA;;FR;;;AC)", True),
        ('D:(XA;;FR;;;AC;(@User.Title == "x"))', True),
        ("D:NO_ACCESS_CONTROL", True),
        ("D:(A;;FA;;;BA)(Z", True),
        ("D:", False),
        ("D:(A;;FR;;;S-1-15-2-1)", True),
        ("D:(A;;FR;;;S-1-15-2-2)", True),
        ("D:(A;;FR;;;S-1-15-2-1111-2222-3333-4444-5555-6666-7777)", True),
        ("D:(A;;FR;;;S-1-15-3-1)", True),
        ("D:(OD;;FA;;;AC)(XD;;FA;;;AC;(@User.x == 1))(A;;FA;;;BA)", True),
        ("D:(OD;;FA;;;AC)(A;;FA;;;BA)", False),
        ("D:(D;;FA;;;AC)(A;;FR;;;AC)", True),
    ],
)
def test_only_a_dacl_that_cannot_admit_app_packages_reads_as_no_grant(sddl, granted):
    assert wic.grants_app_packages(sddl) is granted


def test_the_dacl_of_a_file_reads_back_as_sddl(tmp_path):
    target = tmp_path / "probe.dll"
    target.write_bytes(b"")

    assert wic._dacl_sddl(target).startswith("D:")


def test_the_precheck_reads_the_dacl_of_the_runtime_dll_the_interpreter_loaded(monkeypatch):
    monkeypatch.setattr(sys, "dllhandle", ctypes.WinDLL("kernel32")._handle)

    assert wic.interpreter_dll().name.lower() == "kernel32.dll"


def test_a_silent_dll_not_found_skips_only_when_app_packages_cannot_read_the_dll():
    dll = r"C:\Python\python312.dll"
    unreadable = "D:(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)"

    assert wic.appcontainer_verdict(0, [], dll, None) is None
    assert "can grant an AppContainer" in wic.appcontainer_verdict(0xC0000135, [], dll, unreadable)
    ctypes_failed = ["ImportError: DLL load failed while importing _ctypes: x"]
    assert "cannot import _ctypes" in wic.appcontainer_verdict(
        0xC0000135, ctypes_failed, dll, unreadable
    )
    for code, lines, sddl in (
        (0xC0000135, [], "D:(A;ID;0x1200a9;;;AC)"),
        (0xC0000135, [], None),
        (0xC0000135, ["Fatal Python error"], unreadable),
        (1, [], unreadable),
    ):
        with pytest.raises(RuntimeError, match="the AppContainer check failed"):
            wic.appcontainer_verdict(code, lines, dll, sddl)


class _Recorder:
    def __init__(self, returns, calls=None):
        self.calls = [] if calls is None else calls
        self._returns = returns

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, args))
            result = self._returns.get(name, 1)
            return result(*args) if callable(result) else result

        return call

    def names(self):
        return [name for name, _ in self.calls]


def _deleted_profiles(userenv):
    return [args[0] for name, args in userenv.calls if name == "DeleteAppContainerProfile"]


def test_an_app_container_name_already_taken_is_left_alone(monkeypatch):
    monkeypatch.setattr(wic, "_names", itertools.count())
    taken = f"kirocrew.test.{os.getpid()}.0"
    userenv = _Recorder(
        {
            "CreateAppContainerProfile": lambda name, *_: (
                wic._HRESULT_ALREADY_EXISTS - (1 << 32) if name == taken else 0
            ),
            "DeriveAppContainerSidFromAppContainerName": 0,
            "DeleteAppContainerProfile": 0,
        }
    )

    with wic._app_container(_Recorder({}), userenv):
        pass

    assert "DeriveAppContainerSidFromAppContainerName" not in userenv.names()
    assert _deleted_profiles(userenv) == [f"kirocrew.test.{os.getpid()}.1"]


def test_no_free_app_container_name_deletes_nothing(monkeypatch):
    monkeypatch.setattr(wic, "_names", itertools.count())
    userenv = _Recorder(
        {
            "CreateAppContainerProfile": wic._HRESULT_ALREADY_EXISTS - (1 << 32),
            "DeriveAppContainerSidFromAppContainerName": 0,
            "DeleteAppContainerProfile": 0,
        }
    )

    with pytest.raises(OSError):
        with wic._app_container(_Recorder({}), userenv):
            pass

    assert userenv.names() == ["CreateAppContainerProfile"] * wic._PROFILE_NAME_ATTEMPTS


@pytest.mark.parametrize(
    ("kind", "creator", "attributes"),
    [
        ("caller", "CreateProcessW", 2),
        ("low", "CreateProcessAsUserW", 2),
        ("appcontainer", "CreateProcessW", 3),
    ],
)
def test_a_child_is_in_its_kill_on_close_job_from_creation(monkeypatch, kind, creator, attributes):
    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    calls = []
    kernel32 = _Recorder({"CreateJobObjectW": 77, "WaitForSingleObject": 0}, calls)
    advapi32 = _Recorder({}, calls)
    userenv = _Recorder({"CreateAppContainerProfile": 0, "DeleteAppContainerProfile": 0}, calls)
    monkeypatch.setattr(wic, "_win", lambda: (advapi32, kernel32, userenv))
    monkeypatch.setattr(wic, "_token_for", lambda *args: calls.append(("_token_for", args)) or 55)
    monkeypatch.setattr(
        wic, "msvcrt", types.SimpleNamespace(open_osfhandle=lambda handle, flags: read_fd)
    )

    child = wic.start(kind, ["-c", "pass"])
    try:
        child.output(5.0)
    finally:
        child.close()

    names = kernel32.names()
    created_at = names.index(creator)
    assert [name for name in names if name.startswith("CreateProcess")] == [creator]
    assert names.index("CreateJobObjectW") < names.index("SetInformationJobObject") < created_at
    assert "AssignProcessToJobObject" not in names
    job_sets = [args for name, args in calls if name == "SetInformationJobObject"]
    assert len(job_sets) == 1
    assert job_sets[0][:2] == (77, launcher._JOB_EXTENDED_LIMIT_INFORMATION)
    limits = job_sets[0][2]._obj.BasicLimitInformation.LimitFlags
    assert limits == launcher._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    sizes = [args[1] for name, args in calls if name == "InitializeProcThreadAttributeList"]
    assert sizes == [attributes, attributes]
    job_lists = [
        (at, args[3][0])
        for at, (name, args) in enumerate(calls)
        if name == "UpdateProcThreadAttribute" and args[2] == 0x0002000D
    ]
    assert [job for _, job in job_lists] == [77]
    assert job_lists[0][0] < created_at
    if creator == "CreateProcessAsUserW":
        assert calls[created_at][1][0] == 55
        assert ("CloseHandle", (55,)) in calls
    else:
        assert "_token_for" not in names


@pytest.mark.parametrize("kind", wic.KINDS)
def test_each_child_runs_with_the_token_it_was_asked_for(kind, measured):
    _skip_a_blocked_app_container(kind)
    facts, _ = measured(kind)

    assert (facts["rid"], facts["app_container"], facts["restricted"]) == EXPECTED_LEVEL[kind]


def test_a_child_with_the_callers_token_opens_the_owner_only_gateway_pipe(measured):
    _, opened = measured("caller")

    assert opened == [0]


@pytest.mark.parametrize("kind", BELOW_MEDIUM)
def test_no_child_below_medium_opens_the_owner_only_gateway_pipe_for_writing(kind, measured):
    _skip_a_blocked_app_container(kind)
    _, opened = measured(kind)

    assert opened == [ops.ERROR_ACCESS_DENIED] * 2


def _process_steps(pid, rights):
    return [{"op": "open_process", "pid": pid, "access": access} for access in rights.values()]


def _thread_steps(tids, rights):
    return [
        {"op": "open_thread", "tid": tid, "access": access}
        for tid in tids
        for access in rights.values()
    ]


@SYSTEM_CALLER
def test_a_hardened_low_process_refuses_another_low_process_of_the_user():
    with wic.serving("low", harden=True, threads=2) as server, wic.serving("low") as sibling:
        steps = (
            _process_steps(server["pid"], FORBIDDEN_PROCESS_RIGHTS)
            + _thread_steps([server["main_tid"], *server["extra_tids"]], FORBIDDEN_THREAD_RIGHTS)
            + [{"op": "open_process", "pid": os.getpid(), "access": ops.PROCESS_VM_READ}]
            + [
                {
                    "op": "open_process",
                    "pid": server["pid"],
                    "access": ops.PROCESS_QUERY_LIMITED_INFORMATION | ops.SYNCHRONIZE,
                },
                {"op": "open_process", "pid": sibling["pid"], "access": ops.PROCESS_VM_READ},
                {
                    "op": "open_thread",
                    "tid": sibling["main_tid"],
                    "access": ops.THREAD_SET_CONTEXT,
                },
            ]
        )
        results = wic.probe("low", steps)

    refused, allowed = results[:-3], results[-3:]
    assert len(server["extra_tids"]) == 2
    assert server["main_tid"] in server["tids"]
    assert refused == [ops.ERROR_ACCESS_DENIED] * len(refused)
    assert allowed == [0, 0, 0]


@SYSTEM_CALLER
def test_a_low_process_cannot_start_a_child_under_a_hardened_process():
    with wic.serving("low", harden=True) as server, wic.serving("low") as sibling:
        under_server, under_sibling = wic.probe(
            "low",
            [
                {"op": "spawn_under", "pid": server["pid"]},
                {"op": "spawn_under", "pid": sibling["pid"]},
            ],
        )

    assert under_server == {"stage": "open", "error": ops.ERROR_ACCESS_DENIED}
    assert under_sibling == {"stage": "create", "error": 0, "exit": 7}


def test_a_low_child_reads_the_owner_and_level_of_the_callers_token(measured):
    caller, _ = measured("caller")
    if caller["rid"] > wic.MEDIUM_RID:
        pytest.skip("measured with a Medium caller only, an elevated caller is unmeasured")

    (read,) = wic.probe("low", [{"op": "token_of", "pid": os.getpid()}])

    assert read == {"error": 0, "user": caller["user"], "rid": caller["rid"]}


def test_a_hardened_low_process_still_starts_a_child_that_shares_its_console_or_has_none():
    with wic.serving("low", harden=True, spawn_child=True) as server:
        started = server["spawn_child"]

    assert started["inherit"] == {"error": 0, "exit": 7}
    assert started["none"] == {"error": 0, "exit": 7}
