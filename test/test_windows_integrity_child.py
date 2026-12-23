import os
import secrets

import pytest

if os.name != "nt":
    pytest.skip("integrity levels and AppContainers exist only on Windows", allow_module_level=True)

import _winapi  # noqa: E402
import windows_integrity_child as wic  # noqa: E402
import windows_integrity_probe as ops  # noqa: E402

from kiro_crew.mcp_gateway import transport  # noqa: E402

pytestmark = pytest.mark.timeout(180)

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


@pytest.fixture
def owner_only_pipe():
    handles = []

    def make():
        name = rf"\\.\pipe\kirocrew-test-{secrets.token_hex(16)}"
        handles.append(transport._create_server_pipe(name, True))
        return name

    yield make
    for handle in handles:
        _winapi.CloseHandle(handle)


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


def _skip_a_blocked_app_container(kind):
    if kind == "appcontainer" and (blocked := wic.appcontainer_blocked()):
        pytest.skip(blocked)


@pytest.mark.parametrize("kind", wic.KINDS)
def test_each_child_runs_with_the_token_it_was_asked_for(kind):
    _skip_a_blocked_app_container(kind)
    (facts,) = wic.probe(kind, [{"op": "whoami"}])

    assert (facts["rid"], facts["app_container"], facts["restricted"]) == EXPECTED_LEVEL[kind]


def test_a_child_with_the_callers_token_opens_the_owner_only_gateway_pipe(owner_only_pipe):
    steps = [{"op": "open_pipe", "name": owner_only_pipe(), "access": READ_WRITE}]

    assert wic.probe("caller", steps) == [0]


@pytest.mark.parametrize("kind", BELOW_MEDIUM)
def test_no_child_below_medium_opens_the_owner_only_gateway_pipe_for_writing(kind, owner_only_pipe):
    _skip_a_blocked_app_container(kind)
    steps = [
        {"op": "open_pipe", "name": owner_only_pipe(), "access": access}
        for access in (READ_WRITE, ops.GENERIC_WRITE)
    ]

    assert wic.probe(kind, steps) == [ops.ERROR_ACCESS_DENIED] * len(steps)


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


def test_a_low_child_reads_the_owner_and_level_of_the_callers_token():
    (caller,) = wic.probe("caller", [{"op": "whoami"}])
    if caller["rid"] > wic.MEDIUM_RID:
        pytest.skip("measured with a Medium caller only, an elevated caller is unmeasured")

    (read,) = wic.probe("low", [{"op": "token_of", "pid": os.getpid()}])

    assert read == {"error": 0, "user": caller["user"], "rid": caller["rid"]}


def test_a_hardened_low_process_still_starts_a_child_that_shares_its_console_or_has_none():
    with wic.serving("low", harden=True, spawn_child=True) as server:
        started = server["spawn_child"]

    assert started["inherit"] == {"error": 0, "exit": 7}
    assert started["none"] == {"error": 0, "exit": 7}
