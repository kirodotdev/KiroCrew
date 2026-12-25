"""Browse and terminal targets must still match the saved Coder identity."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from redaction_structured_cases import github_classic

from kiro_crew.coder import session_browse, session_launch
from kiro_crew.coder.client import CoderClient, CoderClientError
from kiro_crew.config import live, paths
from kiro_crew.session_environment import SessionEnvironmentUnavailable
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    # Session Environments are reachable only with the developer flag.
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


pytestmark = pytest.mark.asyncio

SESSION = "dashboard:remote"
URL = "https://coder.example"
# PEM framing for a synthetic key fixture, assembled the way the suite's other
# credential tests build it; the body it wraps is never a real key.
_PEM_DASHES = "-" * 5
_PEM_BEGIN_RSA = f"{_PEM_DASHES}BEGIN RSA PRIVATE KEY{_PEM_DASHES}"
_PEM_END_RSA = f"{_PEM_DASHES}END RSA PRIVATE KEY{_PEM_DASHES}"


def ssh_argv(name):
    return ["coder", "--url", URL, "ssh", "--disable-autostart", name]


@pytest.fixture
def browse_target(tmp_path, monkeypatch):
    config = SimpleNamespace(
        coder_url=URL,
        profiles=[SimpleNamespace(id="dev", template="micro", workdir="/workspace/app")],
    )
    provider = session_launch.CoderSessionEnvironments(config, tmp_path)
    provider.choices.set(SESSION, "dev")
    binding = provider.registry.allocate(
        SESSION, template="micro", preset="", prefix="crewenv", owner_name="dev", deployment_id=URL
    )
    provider.registry.replace(
        replace(binding, workspace_uuid="workspace-id", owner_id="owner-id", state="running")
    )
    record = {
        "id": "workspace-id",
        "name": binding.workspace_name,
        "owner_id": "owner-id",
        "template_name": "micro",
        "status": "running",
    }

    def answer(argv, *_):
        if "whoami" in argv:
            return json.dumps([{"username": "dev", "user_id": "owner-id"}]).encode()
        return json.dumps([record]).encode()

    runner = AsyncMock(side_effect=answer)
    client = CoderClient("coder", URL, "", tmp_path, runner=runner)
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(session_environments=config))
    monkeypatch.setattr(session_launch, "resolve_coder_bin", lambda: "coder")
    monkeypatch.setattr(session_launch.CoderSessionEnvironments, "_client", lambda self: client)
    guest = AsyncMock(return_value=b'{"ok": true}')
    monkeypatch.setattr(session_browse, "run_collect", guest)
    return config, record, runner, guest


async def _access(operation):
    if operation == "browse":
        return await session_browse.browse_session(SESSION, "list", ".")
    if operation == "write":
        return await session_browse.write_session_file(SESSION, "a.txt", "new", "old")
    return await session_browse.remote_terminal_argv(SESSION)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["browse", "write", "terminal"])
@pytest.mark.parametrize(
    ("field", "value"),
    [("id", "replacement"), ("owner_id", "another-owner"), ("template_name", "another-template")],
)
async def test_rebound_workspace_never_executes(browse_target, operation, field, value):
    _config, record, runner, guest = browse_target
    record[field] = value
    with pytest.raises(SessionEnvironmentUnavailable, match="identity has changed"):
        await _access(operation)
    assert runner.call_args_list[0].args[0] == ["coder", "list", "--output", "json"]
    guest.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["browse", "write", "terminal"])
async def test_original_workspace_is_accessible_with_one_read(
    browse_target, operation, monkeypatch
):
    monkeypatch.setenv("CODER_URL", "https://unverified-coder.example")
    _config, record, runner, guest = browse_target
    result = await _access(operation)
    runner.assert_awaited_once()
    assert runner.call_args.args[0] == ["coder", "list", "--output", "json"]
    if operation == "terminal":
        assert result == ssh_argv(record["name"])
        guest.assert_not_awaited()
    else:
        assert result == {"ok": True}
        assert guest.call_args.args[0][:6] == ssh_argv(record["name"])


async def test_a_write_under_another_working_folder_never_executes(browse_target):
    """The folder is checked against the target THIS write resolved, so a profile
    re-pointed between any earlier read and the write cannot redirect it."""
    config, _record, _runner, guest = browse_target
    with pytest.raises(session_browse.WorkdirChanged):
        await session_browse.write_session_file(
            SESSION, "a.txt", "new", "old", workdir="/workspace/old"
        )
    guest.assert_not_awaited()
    assert await session_browse.write_session_file(
        SESSION, "a.txt", "new", "old", workdir="/workspace/app"
    ) == {"ok": True}
    guest.assert_awaited_once()


async def test_the_coder_binary_is_resolved_off_the_loop_once(browse_target, monkeypatch):
    """The PATH search can stall on a slow mount, so it never runs on the loop,
    and the shell that runs reuses the one path it found."""
    import threading

    loop_thread = threading.current_thread()
    seen: list[bool] = []

    def resolve():
        seen.append(threading.current_thread() is not loop_thread)
        return "coder"

    monkeypatch.setattr(session_launch, "resolve_coder_bin", resolve)
    assert await session_browse.remote_terminal_argv(SESSION) == ssh_argv(browse_target[1]["name"])
    assert seen == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["browse", "write", "terminal"])
@pytest.mark.parametrize("owner", ["dev", "someone-else"])
async def test_a_record_without_owner_id_is_matched_by_owner_name(browse_target, operation, owner):
    # Older Coder omits owner_id in `coder list`; the record then names the owner.
    _config, record, _runner, guest = browse_target
    del record["owner_id"]
    record["owner_name"] = owner
    if owner == "dev":
        await _access(operation)
    else:
        with pytest.raises(SessionEnvironmentUnavailable, match="identity has changed"):
            await _access(operation)
        guest.assert_not_awaited()


@pytest.mark.asyncio
async def test_deleted_workspace_is_not_recreated(browse_target):
    _config, _record, runner, guest = browse_target
    runner.side_effect = None
    runner.return_value = b"[]"
    with pytest.raises(SessionEnvironmentUnavailable, match="identity has changed"):
        await _access("browse")
    runner.assert_awaited_once()
    guest.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_identity_lookup_never_executes(browse_target):
    _config, _record, runner, guest = browse_target
    runner.side_effect = CoderClientError("offline")
    with pytest.raises(SessionEnvironmentUnavailable, match="could not verify"):
        await _access("write")
    runner.assert_awaited_once()
    guest.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_deployment_is_refused_before_lookup(browse_target):
    config, _record, runner, guest = browse_target
    config.coder_url = "https://other-coder.example"
    with pytest.raises(SessionEnvironmentUnavailable, match="deployment has changed"):
        await _access("terminal")
    runner.assert_not_awaited()
    guest.assert_not_awaited()


@pytest.mark.asyncio
async def test_stopped_workspace_is_not_started(browse_target):
    _config, record, runner, guest = browse_target
    record["status"] = "stopped"
    result = await _access("terminal")
    assert result == ssh_argv(record["name"])
    runner.assert_awaited_once()
    assert runner.call_args.args[0] == ["coder", "list", "--output", "json"]
    guest.assert_not_awaited()


@pytest.mark.parametrize(
    "first,installs",
    [
        # Guest files from before list/read served only git_status, and say so
        # in a normal reply rather than failing.
        (b'{"error": "op must be git_status"}', 1),
        # A current guest's own refusal of a path is an answer, not old files.
        (b'{"error": "path is outside the root"}', 0),
    ],
)
async def test_browse_reinstalls_outdated_guest_files_once(
    browse_target, monkeypatch, first, installs
):
    _config, _record, _runner, guest = browse_target
    guest.side_effect = [first, b'{"entries": []}']
    install = AsyncMock()
    monkeypatch.setattr(
        session_browse, "RemoteWorkerLaunch", lambda *_: SimpleNamespace(install=install)
    )
    result = await session_browse.browse_session(SESSION, "list", ".")
    assert install.await_count == installs
    assert guest.await_count == 1 + installs
    assert result == (json.loads(first) if not installs else {"entries": []})


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["git_log", "git_diff"])
async def test_a_worker_without_the_read_op_is_reinstalled_once(browse_target, monkeypatch, op):
    _config, _record, _runner, guest = browse_target
    stale = b'{"error": "op must be list, read, git_status, git_log or git_diff"}'
    reply = {"root": "/w", "git": True, "output": ""}
    if op == "git_diff":
        reply = {"root": "/w", "git": True, "old": "same", "new": "same"}
    guest.side_effect = [stale, json.dumps(reply).encode()]
    install = AsyncMock()
    monkeypatch.setattr(session_browse.RemoteWorkerLaunch, "install", install)
    result = await session_browse.browse_session(SESSION, op, "a.txt")
    assert result == {"root": "/w", "git": True, "output": ""}
    install.assert_awaited_once()
    assert guest.await_count == 2
    assert all(
        json.loads(call.args[1])["op"] == ("git_bodies" if op == "git_diff" else op)
        for call in guest.call_args_list
    )


@pytest.mark.asyncio
async def test_a_refused_op_after_reinstalling_is_returned_not_retried(browse_target, monkeypatch):
    _config, _record, _runner, guest = browse_target
    guest.return_value = b'{"error": "op must be list, read or git_status"}'
    install = AsyncMock()
    monkeypatch.setattr(session_browse.RemoteWorkerLaunch, "install", install)
    result = await session_browse.browse_session(SESSION, "git_diff", "a.txt")
    assert result == {"error": "op must be list, read or git_status"}
    install.assert_awaited_once()
    assert guest.await_count == 2


@pytest.mark.asyncio
async def test_other_browse_errors_do_not_reinstall(browse_target, monkeypatch):
    _config, _record, _runner, guest = browse_target
    guest.return_value = b'{"error": "path \'../x\' is outside the workspace /w"}'
    install = AsyncMock()
    monkeypatch.setattr(session_browse.RemoteWorkerLaunch, "install", install)
    result = await session_browse.browse_session(SESSION, "read", "../x")
    assert "outside the workspace" in result["error"]
    install.assert_not_awaited()
    guest.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["git_status", "git_log", "git_diff"])
@pytest.mark.parametrize(
    ("sensitive", "replacement"),
    [
        (github_classic(seed=22), "[REDACTED: credential]"),
        (
            f"aws_secret_access_key={SAMPLE_AWS_SECRET}",
            "aws_secret_access_key=[REDACTED: credential]",
        ),
        (
            "https://h.example/r.git?token=opaque-example",
            "https://h.example/r.git?token=[REDACTED: credential]",
        ),
    ],
)
async def test_git_browse_redacts_output_and_errors_with_framing(
    browse_target, op, sensitive, replacement
):
    _config, _record, _runner, guest = browse_target
    outputs = {
        "git_status": (
            f"## topic...origin/topic [ahead 2]\0R  {sensitive}\0old.txt\0?? keep\nname.txt\0"
        ),
        "git_log": f"abc1234\tDev\t1760850000\tadd {sensitive}\nabc1235\tDev\t1760936400\tclean",
        "git_diff": (
            "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n"
            f"@@ -1,2 +1,2 @@\n context\n-old\n+{sensitive}\n"
        ),
    }
    output = outputs[op]
    error_text = f"fatal: {sensitive}\ntry again\0"
    # A truncated diff reply builds no hunks, so the diff case is a complete one.
    raw = {"git": True, "output": output, "error_text": error_text, "truncated": op != "git_diff"}
    wire = raw.copy()
    if op == "git_diff":
        wire.pop("output")
        wire.update(path="a.txt", old="context\nold\n", new=f"context\n{sensitive}\n")
    guest.return_value = json.dumps(wire).encode()

    result = await session_browse.browse_session(SESSION, op, "a.txt")

    assert result == {
        **raw,
        "output": output.replace(sensitive, replacement),
        "error_text": error_text.replace(sensitive, replacement),
    }
    for field in ("output", "error_text"):
        assert sensitive not in result[field]
        for separator in ("\0", "\n"):
            assert result[field].count(separator) == raw[field].count(separator)
    if op == "git_status":
        assert session_browse.summarize_unsaved(result["output"]) == (
            "2 uncommitted files, 2 unpushed commits"
        )
    assert json.loads(guest.call_args.args[1])["op"] == ("git_bodies" if op == "git_diff" else op)
    guest.assert_awaited_once()


@pytest.mark.asyncio
async def test_git_browse_redacts_failed_reply(browse_target):
    _config, _record, _runner, guest = browse_target
    guest.return_value = json.dumps(
        {"git": False, "code": "git_failed", "error_text": f"fatal: {github_classic(seed=22)}"}
    ).encode()
    result = await session_browse.browse_session(SESSION, "git_log", ".")
    assert result == {
        "git": False,
        "code": "git_failed",
        "error_text": "fatal: [REDACTED: credential]",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("subject", "shown"),
    [
        ("fix Authorization: Bearer", "fix Authorization: Bearer"),
        (
            "fix Authorization: Bearer opaque-example",
            "fix Authorization: Bearer [REDACTED: credential]",
        ),
    ],
)
async def test_git_log_credential_masks_only_its_own_line(browse_target, subject, shown):
    _config, _record, _runner, guest = browse_target
    first = "abc1234\tDev\t1760850000\tfirst"
    third = "abc1236\tDev\t1761022800\tthird"
    output = f"{first}\nabc1235\tDev\t1760936400\t{subject}\n{third}"
    guest.return_value = json.dumps({"git": True, "output": output}).encode()

    result = await session_browse.browse_session(SESSION, "git_log", ".")

    assert result["output"].split("\n") == [
        first,
        f"abc1235\tDev\t1760936400\t{shown}",
        third,
    ]


@pytest.mark.asyncio
async def test_nul_status_record_with_multiline_credential_is_withheld(browse_target):
    _config, _record, _runner, guest = browse_target
    output = "## main\0?? Authorization: Bearer\nopaque-example\0?? keep.txt\0"
    guest.return_value = json.dumps({"git": True, "output": output}).encode()

    result = await session_browse.browse_session(SESSION, "git_status", ".")

    assert result["output"] == (
        "## main\0?? Authorization: Bearer\n[REDACTED: credential]\0?? keep.txt\0"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "shown"),
    [
        (
            "R  Authorization: Bearer\nopaque-example\0old.txt\0?? keep.txt\0",
            "R  Authorization: Bearer\n[REDACTED: credential]\0old.txt\0?? keep.txt\0",
        ),
        (
            "C  new.txt\0Authorization: Bearer\nopaque-example\0?? keep.txt\0",
            "C  new.txt\0Authorization: Bearer\n[REDACTED: credential]\0?? keep.txt\0",
        ),
    ],
)
async def test_a_masked_status_name_keeps_its_code_and_the_rows_after_it(
    browse_target, output, shown
):
    """Only the name is masked: a status code stays, so the panel does not read
    a masked record as a move and swallow the next row as its source."""
    _config, _record, _runner, guest = browse_target
    guest.return_value = json.dumps({"git": True, "output": output}).encode()

    result = await session_browse.browse_session(SESSION, "git_status", ".")

    assert result["output"] == shown


@pytest.mark.asyncio
async def test_git_diff_multiline_credential_keeps_patch_framing(browse_target):
    _config, _record, _runner, guest = browse_target
    guest.return_value = json.dumps(
        {
            "git": True,
            "path": "key",
            "old": None,
            "new": f"{_PEM_BEGIN_RSA}\nQUJD\n{_PEM_END_RSA}\n",
        }
    ).encode()
    result = await session_browse.browse_session(SESSION, "git_diff", "key")
    # Only the key's body is masked; the BEGIN and END lines stay as patch lines.
    assert result == {
        "git": True,
        "output": (
            "diff --git a/key b/key\n--- /dev/null\n+++ b/key\n@@ -0,0 +1,3 @@\n"
            f"+{_PEM_BEGIN_RSA}\n+[REDACTED: credential]\n+{_PEM_END_RSA}\n"
        ),
    }
    assert "QUJD" not in str(result)


@pytest.mark.asyncio
async def test_git_diff_forwards_a_rename_source_and_names_it(browse_target):
    _config, _record, _runner, guest = browse_target
    guest.return_value = json.dumps(
        {
            "git": True,
            "path": "new.txt",
            "old_path": "old.txt",
            "old_mode": "100644",
            "new_mode": "100755",
            "old": "same\n",
            "new": "same\n",
        }
    ).encode()
    result = await session_browse.browse_session(SESSION, "git_diff", "new.txt", "old.txt")
    assert json.loads(guest.call_args.args[1]) == {
        "op": "git_bodies",
        "path": "new.txt",
        "from": "old.txt",
    }
    assert result["output"] == (
        "diff --git a/old.txt b/new.txt\nold mode 100644\nnew mode 100755\n"
        "rename from old.txt\nrename to new.txt\n"
    )
    await session_browse.browse_session(SESSION, "git_status", ".", "old.txt")
    assert "from" not in json.loads(guest.call_args.args[1])
    with pytest.raises(ValueError, match="path is invalid"):
        await session_browse.browse_session(SESSION, "git_diff", "new.txt", "a\0b")


@pytest.mark.asyncio
async def test_read_browse_is_not_redacted(browse_target):
    _config, _record, _runner, guest = browse_target
    raw = {
        "content": "AKIAIOSFODNN7EXAMPLE\n?token=opaque-example\0",
        "output": "AKIAIOSFODNN7EXAMPLE",
        "error_text": "AKIAIOSFODNN7EXAMPLE",
    }
    guest.return_value = json.dumps(raw).encode()
    assert await session_browse.browse_session(SESSION, "read", "a.txt") == raw


@pytest.mark.asyncio
async def test_unsaved_work_counts_raw_guest_records(browse_target, monkeypatch):
    _config, _record, _runner, guest = browse_target
    raw = "## topic...origin/topic [ahead 2]\0R  ?token=opaque\0old.txt\0?? keep\nname.txt\0"
    guest.return_value = json.dumps({"git": True, "output": raw}).encode()
    measured = []
    summarize = session_browse.summarize_unsaved

    def capture(output, **kwargs):
        measured.append(output)
        return summarize(output, **kwargs)

    monkeypatch.setattr(session_browse, "summarize_unsaved", capture)
    assert await session_browse.unsaved_work(SESSION) == "2 uncommitted files, 2 unpushed commits"
    assert measured == [raw]


@pytest.mark.parametrize(
    "output",
    [
        "## topic...origin/topic [ahead 2]\0 M a.py\0R  new.py\0old.py\0?? b.txt\0?? partial/na",
        "## topic...origin/topic [ahead 2]\n M a.py\nR  old.py -> new.py\n?? b.txt\n?? partial/na",
    ],
    ids=["nul", "newline"],
)
def test_unsaved_summary_of_cut_status_drops_partial_record_and_is_a_lower_bound(output):
    assert session_browse.summarize_unsaved(output, truncated=True) == (
        "at least 3 uncommitted files, 2 unpushed commits"
    )
    # The same bytes read as complete count the last record and keep the exact wording.
    assert session_browse.summarize_unsaved(output) == "4 uncommitted files, 2 unpushed commits"


@pytest.mark.asyncio
async def test_unsaved_work_passes_the_guest_cut_flag(browse_target):
    _config, _record, _runner, guest = browse_target
    cut = "## topic...origin/topic\0 M a.py\0?? b.txt\0?? partial/na"
    guest.return_value = json.dumps({"git": True, "output": cut, "truncated": True}).encode()
    assert await session_browse.unsaved_work(SESSION) == "at least 2 uncommitted files"
    guest.return_value = json.dumps({"git": True, "output": cut, "truncated": False}).encode()
    assert await session_browse.unsaved_work(SESSION) == "3 uncommitted files"


@pytest.mark.parametrize("side", ["old", "new"])
@pytest.mark.parametrize("label", ["RSA PRIVATE KEY", "CUSTOM-LABEL"])
def test_unclosed_pem_is_withheld_in_a_complete_body(side, label):
    from kiro_crew.security import REDACTED_CREDENTIAL_TAG

    body = f"visible\n\t-----BEGIN {label}-----\n    YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4\nlast"
    reply = {"git": True, "old": None, "new": None, side: body}
    output = session_browse._git_diff_from_bodies(reply, "f")["output"]
    sign = "-" if side == "old" else "+"
    assert sign + "visible\n" in output
    assert output.endswith(
        (sign + REDACTED_CREDENTIAL_TAG + "\n") * 3 + "\\ No newline at end of file\n"
    )
    assert "YWJjZGVm" not in output and "last" not in output


@pytest.mark.parametrize("footer", ["-----END CERTIFICATE-----", "-----END PRIVATE KEY-----"])
def test_only_a_matching_footer_after_a_pem_begin_closes_it(footer):
    from kiro_crew.security import REDACTED_CREDENTIAL_TAG

    body = "-----END CUSTOM LABEL-----\n  -----BEGIN CUSTOM LABEL-----\n  opaque\n" + footer + "\n"
    reply = {"git": True, "old": None, "new": body}
    output = session_browse._git_diff_from_bodies(reply, "f")["output"]
    assert output.endswith(("+" + REDACTED_CREDENTIAL_TAG + "\n") * 3)
    assert "opaque" not in output


@pytest.mark.parametrize(
    "opener",
    [
        "key: " + _PEM_BEGIN_RSA,
        '  "private_key": "' + _PEM_BEGIN_RSA,
        "ssh_key=" + _PEM_BEGIN_RSA,
    ],
)
def test_a_field_prefixed_unclosed_pem_is_withheld(opener):
    """An opener after a field prefix, with no footer, is still withheld through
    EOF: the shared redactor masks the header line but not a 32-column body."""
    import base64
    import secrets

    from kiro_crew.security import REDACTED_CREDENTIAL_TAG

    blob = base64.b64encode(secrets.token_bytes(600)).decode()
    key_lines = ["  " + blob[i : i + 32] for i in range(0, len(blob), 32)]
    body = "config:\n" + opener + "\n" + "\n".join(key_lines) + "\n"
    reply = {"git": True, "old": None, "new": body}
    output = session_browse._git_diff_from_bodies(reply, "f")["output"]
    assert "+config:\n" in output
    assert output.endswith(("+" + REDACTED_CREDENTIAL_TAG + "\n") * (len(key_lines) + 1))
    assert not any(line.strip() in output for line in key_lines)


def test_a_field_prefixed_footer_closes_its_pem():
    """A closed block is left to the shared redactor: nothing after it is withheld."""
    body = "a: " + _PEM_BEGIN_RSA + "\n  opaque\nb: " + _PEM_END_RSA + "\nafter\n"
    assert session_browse._withhold_unclosed_pem(body) == body
    reply = {"git": True, "old": None, "new": body}
    assert "+after\n" in session_browse._git_diff_from_bodies(reply, "f")["output"]


def _diff_built_by_git_in_linear_work(monkeypatch, build_reply, path, sizes):
    """``_git_diff_from_bodies`` at two sizes, the second twice the first.

    Asserts each diff's hunks are what ONE ``git diff --no-index`` returned, and
    that doubling the bodies at most about doubles the instructions this thread
    executes around git (the masking, the header, the hunk split). Git's reply is
    recorded first and then replayed, so the count reads only this process's
    Python, which an in-process matcher such as difflib's would dominate. Git's
    own time is bounded by its 10 s timeout, which the caller's ``truncated``
    check turns into a failure. Returns the larger size's result.
    """
    from denied_commands_security_helpers import _interpreter_work

    real = session_browse.no_index_diff
    work = []
    result = None
    for size in sizes:
        reply = build_reply(size)
        patches = []

        def record(old, new, **kwargs):
            patches.append(real(old, new, **kwargs))
            return patches[-1]

        with monkeypatch.context() as m:
            m.setattr(session_browse, "no_index_diff", record)
            result = session_browse._git_diff_from_bodies(reply, path)
        assert len(patches) == 1, f"{len(patches)} git diffs built one file's hunks"

        replayed = []

        def replay(old, new, **kwargs):
            replayed.append(1)
            return patches[0]

        out = []
        with monkeypatch.context() as m:
            m.setattr(session_browse, "no_index_diff", replay)
            work.append(
                _interpreter_work(
                    lambda: out.append(session_browse._git_diff_from_bodies(reply, path))
                )
            )
        assert replayed == [1] and out == [result]
    small, large = work
    assert 0 < small and large <= small * 5 // 2, f"{work} instructions at sizes {sizes}"
    return result


def test_reordered_repeated_lines_get_their_hunks_from_git(monkeypatch):
    """100 distinct lines x 200, reversed: difflib's matcher would compare 4M
    pairs per pass (measured: over a minute). Git's own diff builds the hunks."""

    def build_reply(repeats):
        body = "".join(f"line-{i:03d} value\n" for i in range(100)) * repeats
        return {
            "git": True,
            "old": body,
            "new": "".join(reversed(body.splitlines(keepends=True))),
            "old_mode": "100644",
            "new_mode": "100755",
        }

    result = _diff_built_by_git_in_linear_work(monkeypatch, build_reply, "big.txt", (100, 200))
    assert not result.get("truncated")
    assert result["output"].startswith(
        "diff --git a/big.txt b/big.txt\nold mode 100644\nnew mode 100755\n"
        "--- a/big.txt\n+++ b/big.txt\n@@ "
    )
    assert "\n-line-000 value\n" in result["output"]
    assert "\n+line-099 value\n" in result["output"]


def test_unique_lines_with_swapped_neighbours_get_their_hunks_from_git(monkeypatch):
    """Every match is one line long, which made difflib rescan a shrinking range
    per match (10,000 lines took about ten seconds). Git's own diff builds the hunks."""

    def build_reply(lines):
        old = [f"{i}\n" for i in range(lines)]
        new = list(old)
        for i in range(0, len(new) - 1, 2):
            new[i], new[i + 1] = new[i + 1], new[i]
        return {"git": True, "old": "".join(old), "new": "".join(new)}

    result = _diff_built_by_git_in_linear_work(monkeypatch, build_reply, "moved.txt", (5000, 10000))
    assert not result.get("truncated")
    assert result["output"].startswith("diff --git a/moved.txt b/moved.txt\n--- a/moved.txt\n")
    assert result["output"].endswith("\n 9999\n+9998\n")


def _canned_git_diff(patch, calls):
    def fake(old, new, *, git, env):
        calls.append((old, new, tuple(git), env.get("GIT_ATTR_NOSYSTEM")))
        return patch

    return fake


def test_the_panel_takes_its_hunks_from_the_shared_git_diff_of_masked_bodies(monkeypatch):
    calls = []
    patch = "diff --git a/x b/y\n--- a/x\n+++ b/y\n@@ -1 +1 @@ ctx\n-old\n+new\n"
    monkeypatch.setattr(session_browse, "no_index_diff", _canned_git_diff(patch, calls))
    reply = {"git": True, "old": "Authorization: Bearer opaque-example\n", "new": "two\n"}

    result = session_browse._git_diff_from_bodies(reply, "f.txt")

    masked = "Authorization: Bearer [REDACTED: credential]\n"
    assert calls == [(masked, "two\n", session_browse._NO_INDEX_GIT, "1")]
    assert result["output"] == (
        "diff --git a/f.txt b/f.txt\n--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@ ctx\n-old\n+new\n"
    )


def test_the_panel_diff_uses_the_file_panels_git_argv():
    """One git argv for the one ``git diff --no-index`` both panels run."""
    import ast
    from pathlib import Path

    from kiro_crew.dashboard.file_diff.sides import GIT_HARDENED

    editor = Path(session_browse.__file__).parents[1] / "dashboard" / "file_api" / "editor.py"
    lists = [
        ast.literal_eval(node.value)
        for node in ast.walk(ast.parse(editor.read_text(encoding="utf-8")))
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_git" for t in node.targets)
    ]
    assert lists == [list(session_browse._NO_INDEX_GIT)]
    # The paged diff's engine runs the same prefix, so the three cannot drift apart.
    assert GIT_HARDENED == tuple(session_browse._NO_INDEX_GIT)


@pytest.mark.parametrize(
    ("patch", "extended", "output"),
    [
        ("Binary files a/x and b/y differ\n", False, "Binary files a/f and b/f differ\n"),
        ("", True, "old mode 100644\nnew mode 100755\n"),
        ("", False, None),
    ],
)
def test_a_patch_without_hunks_shows_binary_or_the_header_alone(
    monkeypatch, patch, extended, output
):
    monkeypatch.setattr(session_browse, "no_index_diff", _canned_git_diff(patch, []))
    reply = {"git": True, "old": "a\n", "new": "a\n"}
    if extended:
        reply.update(old_mode="100644", new_mode="100755")

    result = session_browse._git_diff_from_bodies(reply, "f")

    assert result["output"] == ("" if output is None else "diff --git a/f b/f\n" + output)


def test_a_git_diff_past_its_timeout_gets_the_cut_off_reply(monkeypatch):
    def slow(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("git", 10)

    monkeypatch.setattr(session_browse, "no_index_diff", slow)
    reply = {"git": True, "old": "a\n", "new": "b\n", "old_mode": "100644", "new_mode": "100755"}

    result = session_browse._git_diff_from_bodies(reply, "f")

    assert result == {
        "git": True,
        "truncated": True,
        "output": "diff --git a/f b/f\nold mode 100644\nnew mode 100755\n",
    }


@pytest.mark.parametrize(
    "error", [subprocess.CalledProcessError(128, "git"), FileNotFoundError("git")]
)
def test_a_failed_git_diff_serves_no_patch(monkeypatch, error):
    def failing(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(session_browse, "no_index_diff", failing)

    result = session_browse._git_diff_from_bodies({"git": True, "old": "a\n", "new": "b\n"}, "f")

    assert result == {
        "git": False,
        "code": "git_failed",
        "error_text": "the gateway could not build the diff",
    }


def test_a_large_file_with_scattered_edits_still_gets_its_hunks():
    old = [f"row {i} some ordinary source text\n" for i in range(20000)]
    new = list(old)
    for i in range(0, 20000, 997):
        new[i] = f"row {i} edited\n"
    result = session_browse._git_diff_from_bodies(
        {"git": True, "old": "".join(old), "new": "".join(new)}, "src.txt"
    )
    assert not result.get("truncated")
    assert "+row 997 edited\n" in result["output"]


@pytest.mark.parametrize("renamed", [False, True])
def test_many_short_repeated_lines_have_a_bounded_diff(renamed, monkeypatch):
    def build_reply(lines):
        reply = {
            "git": True,
            "old": "a\n" * lines,
            "new": "a\n" * (lines - 1) + "b\n",
            "old_mode": "100644",
            "new_mode": "100755",
        }
        if renamed:
            reply["old_path"] = "before"
        return reply

    result = _diff_built_by_git_in_linear_work(monkeypatch, build_reply, "after", (32768, 65536))
    assert not result.get("truncated")
    assert "old mode 100644\nnew mode 100755\n" in result["output"]
    assert "-a\n+b\n" in result["output"]
    assert ("rename from before\nrename to after\n" in result["output"]) == renamed
