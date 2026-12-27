"""The rules of the pods' Kiro API key on an attached host, one by one.

What is pinned: the two attach sentences (the key one is one sentence of at most 20 words,
and the owner action's card reads the same words the route answers); a pod pack opens
only for its run, its pod and its receive key, never carries an engine key, and a
pods-only bundle saves the pod key alone on a launched host too; the host helper opens a
pack once and deletes the private half first; the key it writes is what the pod's own
reader reads, at 0600; a ``key_wait`` nobody answers ends with ``key_wait_timed_out`` and
no private half; the ``key`` verb carries its pack on standard input and runs only with
the attach lane's files; the patterns on both sides agree; and the removal marks a host
it cannot reach ``key_remove_pending`` with its last error, runs first on the next verb,
and refuses an ``up`` while it fails.

Also pinned, for the delivery's drain: a running pod whose boot recorded no sign-in mode
reports only the host's delivery; a removal ends every pod's earlier delivery, so a key
another pod receives later signs none of them in; a pack reaches no wait whose worker is
gone or whose deadline passed; a private half that cannot be deleted refuses the pack and
fails the removal; the delivery polls the narrow ``key_status``; a receive helper that
cannot start lets the pod go up signed out; a removal never reaches a host a detach
marked unless it is the detach's own, which waits for one under way; and a key a
preflight finds in the folder is taken off by a withdrawal whichever attachment left it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import host_pods_key as hpk
from kiro_crew.apps import hosts_attach as ha
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import api_key_seal as seal
from kiro_crew.cloud import attach_engine as ae
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import pod_key_seam
from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.platform.interfaces_pods import PodRunResult, PodTransportError
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, until_parked

if sys.platform == "win32":
    pytest.skip("the attach lane is POSIX", allow_module_level=True)

from kiro_crew.cloud import host_pod_job as job_mod  # noqa: E402 - requires fcntl
from kiro_crew.cloud import host_pod_job_key as job_key  # noqa: E402 - requires fcntl

KEY = "ksk_" + synth(40, seed=31)
#: The pod sign-in seam itself, which the ``removal`` fixture replaces.
_REAL_POD_SIGN_IN = pod_key_seam._pod_sign_in
RUN = "0123456789abcdef0123456789abcdef"


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


# ── the sentences ──


def test_the_key_sentence_is_one_sentence_of_at_most_twenty_words() -> None:
    text = ae.attach_notice("dev", key=True)
    assert text == (
        "A pod there runs as dev, can read and change that user's files, and receives "
        "the pods' Kiro API key."
    )
    assert len(text.split()) <= 20 and text.count(".") == 1 and text.endswith(".")
    assert ae.attach_notice("dev", key=False) == (
        "A pod there runs as dev and can read and change that user's files."
    )
    assert ae.attach_notice("", key=True).startswith("A pod there runs as the ssh user,")


def test_the_cards_lines_use_the_route_sentence_word_for_word() -> None:
    from kiro_crew.owner_actions import request_kinds as rk

    facts = {"destination": "d", "name": "dev@h", "user": "dev", "host_key_checked": True}
    assert rk._line_attach({**facts, "key": True}, "Fleet").endswith(
        ae.attach_notice("dev", key=True)
    )
    assert rk._line_attach({**facts, "key": False}, "Fleet").endswith(
        ae.attach_notice("dev", key=False)
    )
    args = {"destination": "d", "port": 0, "label": ""}
    assert rk._attach_args(args, {**facts, "key": True}, "fleet")["notice_id"] == (
        ae.ATTACH_KEY_NOTICE_ID
    )
    check = {"label": "lab", "destination": "d", "user": "dev", "key": True}
    assert rk._line_check(check, "Fleet").endswith(ae.attach_notice("dev", key=True))
    assert rk._line_check({"label": "lab", "destination": "d"}, "Fleet") == ""


def test_only_an_acknowledged_check_asks_the_owner() -> None:
    from kiro_crew.owner_actions import request_kinds as rk

    spec = rk.REQUEST_KINDS["host.check"]
    assert spec.question is False and spec.needs_answer({"job_id": "a" * 12}) is False
    assert spec.needs_answer(rk._clean_check({"job_id": "a" * 12, "acknowledged": True}))
    with pytest.raises(rk.BadRequest):
        rk._clean_check({"job_id": "a" * 12, "acknowledged": "yes"})


def test_only_an_answer_to_this_question_acknowledges_a_sentence() -> None:
    from kiro_crew.owner_actions.model import Actor

    answered = ("page", "card", "channel:slack", "mode:trust", "mode:yolo")
    assert all(Actor(via=v, host_owner=True).answered_for_this for v in answered)
    assert not any(Actor(via=v, host_owner=True).answered_for_this for v in ("tool", "grant:g1"))
    # A Shared Crew teammate's answer, or a mode on their turn, is an answer but not the
    # machine owner's.
    assert all(Actor(via=v).answered_here for v in answered)
    assert not any(Actor(via=v).answered_for_this for v in answered)


# ── the pack ──


def test_a_pod_pack_opens_only_for_its_run_its_pod_and_its_receive_key() -> None:
    _private, public = seal.new_receiver()
    text = seal.pod_pack(KEY, "api_key", run=RUN, pod="p1", public=public)
    assert seal.open_pod_pack(text, run=RUN, pod="p1", public=public) == (KEY, "api_key")
    for wrong in ({"run": "f" * 32}, {"pod": "p2"}, {"public": seal.new_receiver()[1]}):
        bound = {"run": RUN, "pod": "p1", "public": public, **wrong}
        with pytest.raises(seal.SealError):
            seal.open_pod_pack(text, **bound)
    engine = json.dumps({**json.loads(text), "kiro_api_key": KEY})
    with pytest.raises(seal.SealError):
        seal.open_pod_pack(engine, run=RUN, pod="p1", public=public)
    with pytest.raises(seal.SealError):
        seal.open_pod_pack(KEY, run=RUN, pod="p1", public=public)


def test_a_pods_only_bundle_saves_the_pod_key_alone(monkeypatch, tmp_path) -> None:
    from kiro_crew import cli_kas_api_key as cli

    saved: dict[str, Any] = {}
    monkeypatch.setattr(cli, "_save", lambda key: saved.setdefault("engine", key) and 0)
    monkeypatch.setattr(
        "kiro_crew.cloud.pod_key_seam.save_pod_key_here",
        lambda key, mode: (saved.setdefault("pod", (key, mode)), ("", ""))[1],
    )
    private, public = seal.new_receiver()
    monkeypatch.setattr(cli, "_take_receive_key", lambda _payload: private)
    sealed = seal.seal(seal.bundle("", KEY, "api_key"), public)
    monkeypatch.setattr(cli, "_read_line", lambda: sealed)
    assert cli._sealed() == 0
    assert saved == {"pod": (KEY, "api_key")}


# ── the host helper and the files the pod reads ──


def _helper(*args: str, stdin: str = "", env: dict | None = None) -> dict:
    done = subprocess.run(
        [sys.executable, str(Path(job_key.__file__).with_name("host_pod_key.py")), *args],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        env={**os.environ, **(env or {})},
    )
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_helper_opens_a_pack_once_and_deletes_the_private_half_first(tmp_path) -> None:
    folder, crew = tmp_path / "pods" / "p1", tmp_path / "crew"
    made = _helper("receive", str(folder))
    private = folder / job_key.PRIVATE_LEAF
    assert made["ok"] is True and oct(private.stat().st_mode & 0o777) == "0o600"
    pack = seal.seal(
        seal.pod_pack(KEY, "api_key", run=RUN, pod="p1", public=made["public"]), made["public"]
    )
    assert _helper("open", str(folder), "p1", RUN, str(crew), stdin=pack + "\n") == {"ok": True}
    assert not private.exists()
    again = _helper("open", str(folder), "p1", RUN, str(crew), stdin=pack + "\n")
    assert again == {"ok": False, "code": job_key.NOT_WAITING}
    assert KEY in (crew / ".env").read_text(encoding="utf-8")


def test_the_helper_refuses_a_pack_for_another_pod_and_keeps_no_private_half(tmp_path) -> None:
    folder, crew = tmp_path / "pods" / "p1", tmp_path / "crew"
    made = _helper("receive", str(folder))
    pack = seal.seal(
        seal.pod_pack(KEY, "api_key", run=RUN, pod="p2", public=made["public"]), made["public"]
    )
    answer = _helper("open", str(folder), "p1", RUN, str(crew), stdin=pack + "\n")
    assert answer == {"ok": False, "code": job_key.PACK_REFUSED}
    assert not (folder / job_key.PRIVATE_LEAF).exists() and not (crew / ".env").exists()


def _in_process(monkeypatch, capsys, *args: str, stdin: str = "") -> tuple[int, dict]:
    from kiro_crew.cloud import host_pod_key as helper

    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = helper.main(list(args))
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_the_helper_in_process_answers_each_step(tmp_path, monkeypatch, capsys) -> None:
    folder, crew = tmp_path / "pods" / "p1", tmp_path / "crew"
    code, made = _in_process(monkeypatch, capsys, "receive", str(folder))
    assert code == 0 and made["ok"] is True
    assert _in_process(monkeypatch, capsys, "receive", str(folder)) == (
        1,
        {"ok": False, "code": job_key.PYTHON_UNUSABLE},
    )
    pack = seal.seal(
        seal.pod_pack(KEY, "api_key", run=RUN, pod="p1", public=made["public"]), made["public"]
    )
    opened = _in_process(monkeypatch, capsys, "open", str(folder), "p1", RUN, str(crew), stdin=pack)
    assert opened == (0, {"ok": True}) and not (folder / job_key.PRIVATE_LEAF).exists()
    again = _in_process(monkeypatch, capsys, "open", str(folder), "p1", RUN, str(crew), stdin=pack)
    assert again == (1, {"ok": False, "code": job_key.NOT_WAITING})
    assert _in_process(monkeypatch, capsys, "nope") == (
        1,
        {"ok": False, "code": "invalid_argument"},
    )


def test_the_helper_in_process_refuses_a_bad_pack_a_mode_and_a_failed_save(
    tmp_path, monkeypatch, capsys
) -> None:
    folder, crew = tmp_path / "pods" / "p1", tmp_path / "crew"
    refused = {"ok": False, "code": job_key.PACK_REFUSED}
    _, made = _in_process(monkeypatch, capsys, "receive", str(folder))
    args = ("open", str(folder), "p1", RUN, str(crew))
    assert _in_process(monkeypatch, capsys, *args, stdin="not-a-pack") == (1, refused)
    _, made = _in_process(monkeypatch, capsys, "receive", str(folder))
    host_mode = seal.seal(
        seal.pod_pack(KEY, "host", run=RUN, pod="p1", public=made["public"]), made["public"]
    )
    assert _in_process(monkeypatch, capsys, *args, stdin=host_mode) == (1, refused)
    _, made = _in_process(monkeypatch, capsys, "receive", str(folder))
    pack = seal.seal(
        seal.pod_pack(KEY, "api_key", run=RUN, pod="p1", public=made["public"]), made["public"]
    )
    monkeypatch.setattr(job_key, "save_key", lambda crew_dir, key: job_key.SAVE_FAILED)
    assert _in_process(monkeypatch, capsys, *args, stdin=pack) == (
        1,
        {"ok": False, "code": job_key.SAVE_FAILED},
    )


def test_the_saved_key_is_what_the_pods_own_reader_reads(tmp_path) -> None:
    from kiro_crew.pod import sign_in

    crew = tmp_path / "crew"
    crew.mkdir()
    (crew / ".env").write_text("OTHER=1\nPOD_KIRO_API_KEY=old\n", encoding="utf-8")
    assert job_key.save_key(str(crew), KEY) == ""
    assert (crew / ".env").read_text(encoding="utf-8") == f"OTHER=1\nPOD_KIRO_API_KEY={KEY}\n"
    assert oct((crew / ".env").stat().st_mode & 0o777) == "0o600"
    resolved = sign_in.resolve({}, str(crew))
    assert resolved.mode == "api_key" and resolved.key == KEY
    assert job_key.remove_key(str(crew)) is True
    assert (crew / ".env").read_text(encoding="utf-8") == "OTHER=1\n"
    assert sign_in.resolve({}, str(crew)).key == ""


def test_the_key_is_never_written_through_a_symlink(tmp_path) -> None:
    crew = tmp_path / "crew"
    crew.mkdir()
    outside = tmp_path / "elsewhere"
    outside.write_text("", encoding="utf-8")
    (crew / ".env").symlink_to(outside)
    assert job_key.save_key(str(crew), KEY) == job_key.SAVE_FAILED
    assert outside.read_text(encoding="utf-8") == ""


def test_the_host_key_pattern_is_the_settings_forms(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers.kas_api_key import key_problem

    for key in (KEY, "a" * 8, "a" * 4096, "x#y" * 4, 'q"' * 5, "sp ace-key", "a" * 7, "é" * 9):
        assert bool(job_key.KEY_RE.match(key)) == (key_problem(key) == ""), key


def test_the_patterns_agree_on_both_sides() -> None:
    assert hpk._RUN_RE.pattern == job_key.RUN_RE.pattern == hps.RUN_ID.pattern
    assert hpk._PUBLIC_RE.pattern == job_key.PUBLIC_RE.pattern
    assert hps.PACK.pattern == job_key.PACK_RE.pattern
    assert (
        job_key.ENV_NAME
        == __import__("kiro_crew.config.loader_credentials", fromlist=["x"]).CRED_POD_KIRO_API_KEY
    )
    assert job_mod.PHASE_SECS["key_wait"] <= 120 and "key_wait" in job_mod.LIVE_PHASES
    assert sum(job_mod.PHASE_SECS.values()) < job_mod.JOB_MAX_SECS


# ── the wait ──


@pytest.fixture()
def host_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "kirocrew-host-pods"))
    monkeypatch.setenv("KCHP_CONFINE", "1")
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setenv("KCHP_LOGIN_PATH", "")
    return job_mod


def test_a_wait_nobody_answers_ends_timed_out_with_no_private_half(host_job, monkeypatch) -> None:
    monkeypatch.setitem(host_job.PHASE_SECS, "key_wait", 1)
    host_job.write_state("p1", phase="provisioning")
    spent = job_key.wait(host_job, "p1", sys.executable)
    state = host_job.read_state("p1")
    assert spent >= host_job.PHASE_SECS["key_wait"]
    assert state["key_state"] == job_key.NOT_DELIVERED
    assert state["key_error"] == job_key.WAIT_TIMED_OUT
    assert not state["key_public"] and not state["key_run"]
    assert not (Path(host_job.pod_dir("p1")) / job_key.PRIVATE_LEAF).exists()


def test_a_wait_on_a_host_that_is_not_attached_never_starts(host_job, monkeypatch) -> None:
    monkeypatch.delenv("KCHP_CONFINE")
    assert job_key.wait(host_job, "p1", sys.executable) == 0.0
    assert host_job.read_state("p1")["key_error"] == job_key.NOT_CONFINED
    with pytest.raises(host_job.JobError) as refused:
        job_key.remove(host_job)
    assert refused.value.code == job_key.NOT_CONFINED


@pytest.mark.parametrize(
    "state",
    [
        {"phase": "provisioning", "key_run": RUN},
        {"phase": "key_wait", "key_run": "f" * 32},
        {"phase": "key_wait", "key_run": RUN, "key_state": "delivered"},
    ],
)
def test_a_pack_for_no_waiting_run_never_reaches_the_helper(host_job, monkeypatch, state) -> None:
    host_job.write_state("p1", key_python=sys.executable, **state)
    private = Path(host_job.pod_dir("p1")) / job_key.PRIVATE_LEAF
    private.write_bytes(b"x" * 32)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("A" * 80 + "\n"))
    with pytest.raises(host_job.JobError) as refused:
        job_key.deliver(host_job, "p1", RUN)
    assert refused.value.code == job_key.NOT_WAITING and private.exists()


def test_a_wait_without_a_usable_python_lets_the_pod_go_up_signed_out(host_job) -> None:
    job_key.wait(host_job, "p1", "")
    assert host_job.read_state("p1")["key_error"] == job_key.PYTHON_UNUSABLE


def test_another_pod_can_receive_during_a_keyed_boot_but_removal_waits(
    host_job, monkeypatch
) -> None:
    crew = job_key.crew_dir(host_job)
    assert job_key.save_key(crew, KEY) == ""
    host_job.write_state("p1", key_state=job_key.DELIVERED)
    host_job.write_state("p2", phase="key_wait", key_run=RUN, key_python=sys.executable)
    folder = host_job.pod_dir("p2")
    public = _helper("receive", folder)["public"]
    pack = seal.seal(seal.pod_pack(KEY, "api_key", run=RUN, pod="p2", public=public), public)
    monkeypatch.setattr(sys, "stdin", io.StringIO(pack + "\n"))
    # Take real independent flock descriptors; a conflict needs no polling in this test.
    lock = job_key._locked
    monkeypatch.setattr(job_key, "_locked", lambda job, *_, **kw: lock(job, 0, **kw))
    # p2's waiting worker runs (a delivery takes a pack only for a live wait).
    monkeypatch.setattr(host_job, "liveness", lambda name, state: (state, True))
    with job_key.up_sign_in(host_job, "p1") as mode:
        assert mode == job_key.SIGN_IN_FLAG_KEY
        assert job_key.deliver(host_job, "p2", RUN) == {"key": job_key.DELIVERED}
        with pytest.raises(host_job.JobError) as error:
            job_key.remove(host_job)
        assert error.value.code == job_key.KEY_BUSY and job_key.has_key(crew)
    assert job_key.remove(host_job)["removed"] is True


def test_wait_never_changes_the_delivery_state_without_its_lock(host_job, monkeypatch) -> None:
    @contextlib.contextmanager
    def busy(*_args, **_kwargs):
        yield False

    monkeypatch.setitem(host_job.PHASE_SECS, "key_wait", 0)
    monkeypatch.setattr(job_key, "_locked", busy)
    host_job.write_state("p1", phase="provisioning")
    with pytest.raises(host_job.JobError) as error:
        job_key.wait(host_job, "p1", sys.executable)
    assert error.value.code == job_key.KEY_BUSY
    state = host_job.read_state("p1")
    assert state["key_state"] == "" and state["key_run"] and state["key_public"]
    assert (Path(host_job.pod_dir("p1")) / job_key.PRIVATE_LEAF).is_file()


# ── the verb on the wire ──


def test_the_key_verb_carries_its_pack_on_standard_input_only() -> None:
    pack = "A" * 120
    text = hps.script("key", "p1", RUN, stdin=pack, files=hps.ATTACHED_JOB_FILES)
    last = text.rstrip().splitlines()
    assert last[-3].endswith(f"key p1 {RUN} <<'KCHP_PACK_END'")
    assert last[-2:] == [pack, "KCHP_PACK_END"]
    for refused in (
        lambda: hps.script("key", "p1", RUN, stdin=pack),
        lambda: hps.script("key", "p1", RUN, files=hps.ATTACHED_JOB_FILES),
        lambda: hps.script(
            "key", "p1", RUN, stdin="a\nKCHP_PACK_END", files=hps.ATTACHED_JOB_FILES
        ),
        lambda: hps.script("status", "p1", stdin=pack, files=hps.ATTACHED_JOB_FILES),
        lambda: hps.script("key_remove"),
    ):
        with pytest.raises(hps.ScriptRefused):
            refused()
    assert "host_pod_key.py" not in hps.script("status", "p1")
    assert "host_pod_key.py" in hps.script("status", "p1", files=hps.ATTACHED_JOB_FILES)


# ── the removal ──


class _Lane:
    """A transport whose ``run`` answers ``key_remove`` or cannot reach the host."""

    job_files = hps.ATTACHED_JOB_FILES

    def __init__(self) -> None:
        self.reachable = False
        self.building = self.stuck = False
        self.verbs: list[str] = []
        self.status = {"ok": True, "phase": "up", "pod": {"status": "up"}}

    def run(self, script: str, *, timeout_secs: float, **_kw: Any) -> PodRunResult:
        found = re.search(r'exec "\$KCHO_PY" "\$J" (\S+)', script)
        verb = found.group(1) if found else ""
        self.verbs.append(verb)
        if not self.reachable:
            raise PodTransportError("host_unreachable: the host did not answer")
        answer = {"ok": True, "removed": True} if verb == "key_remove" else {"ok": True}
        if verb in ("status", "key_status"):
            answer = dict(self.status)
        if verb == "down":
            self.building = self.stuck
        if verb == "key_remove" and self.building:
            answer = {"ok": False, "code": "key_busy", "detail": "a pod start holds the key"}
        return PodRunResult(0, hps.RESULT_MARK + json.dumps(answer) + "\n", "")

    def close_shared(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _reads_run_as_scripts(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """This file's lanes have no forward: a pod read runs as its script, which they inspect."""
    from kiro_crew.apps import host_pods_sdk as pods_sdk

    async def _read(lane: Any, _parts: Any, verb: str, name: str, *rest: Any) -> Any:
        return await pods_sdk._verb(lane, verb, name, row=rest[-1])

    _floor_monkeypatch.setattr(pods_sdk, "_answer", _read)


@pytest.fixture()
def removal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    rows: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "")
    monkeypatch.setattr(ha, "app_is_gone", lambda _app: False)
    monkeypatch.setattr(ha, "current_install", lambda _app: "install-one")
    lane = _Lane()
    monkeypatch.setattr(
        st, "read_config", lambda *_: st.SshConfig("u", "h.example.test", 22, True, False)
    )
    monkeypatch.setattr(
        "kiro_crew.cloud.pod_key_seam._pod_sign_in",
        lambda: SimpleNamespace(saved_mode=lambda: "host"),
    )
    monkeypatch.setattr(hpk, "_transport", lambda _job: lane)
    monkeypatch.setattr(ae.AttachEngine, "pod_transport", lambda self, **_kw: lane)
    monkeypatch.setattr("kiro_crew.cloud.pod_key_seam.has_pod_key_to_send", lambda: False)
    limits = SimpleNamespace(max_live_per_app=2, lifetime_hours=4, sizes=[], max_attached_per_app=2)
    monkeypatch.setattr(hosts, "_limits", lambda: limits)
    state = SimpleNamespace(
        owner_id="o",
        cloud_launch_sync=True,
        cloud_launch_store=lj.LaunchJobStore(root=tmp_path / "jobs"),
    )

    async def attach() -> Any:
        job = await ha.create(
            state,
            app="app1",
            destination="u@h.example.test",
            port=0,
            label="",
            facts={
                "user": "u",
                "hostname": "h.example.test",
                "resolved_port": 22,
                "install": "install-one",
            },
        )
        facts = {"key_delivered": True, "preflight": {"ok": True}, "folder_made": True}
        return await ha.update_facts(state, job.id, facts)

    job = _run(attach())
    return SimpleNamespace(state=state, lane=lane, job=job, rows=rows)


def test_an_unreachable_host_keeps_the_removal_pending_with_its_last_error(removal) -> None:
    outcome = _run(hpk.after_sign_in_change(removal.state))
    assert outcome == {"removed": [], "pending": [removal.job.id]}
    view = hosts.host_view(removal.state.cloud_launch_store.get(removal.job.id))["attach"]
    assert view["key_remove_pending"] is True and view["key_delivered"] is True
    assert view["key_remove_error"].startswith("TransportFailed: host_unreachable")


def test_a_failed_removal_keeps_the_host_pending_whoever_ran_it(removal) -> None:
    error = _run(hpk.remove_on(removal.state, removal.job))
    fresh = removal.state.cloud_launch_store.get(removal.job.id)
    assert error and fresh.attach["key_remove_pending"] is True
    assert fresh.attach["key_remove_error"] == error


@pytest.mark.parametrize("ends", [True, False], ids=["its-down-ends-it", "it-goes-on"])
def test_a_detach_during_a_build_takes_the_key_off_once_the_pods_stopped(removal, ends) -> None:
    lane, store = removal.lane, removal.state.cloud_launch_store
    lane.reachable = lane.building = True
    lane.stuck = not ends
    removal.job.app_pods = ["p1"]
    store.save(removal.job)
    _job, answer = _run(ha.detach(removal.state, removal.job))
    ran = [verb for verb in lane.verbs if verb in ("key_remove", "down")]
    assert ran == ["key_remove", "down", "key_remove"]
    assert answer["key_left"] is (not ends)
    assert (ha.KEY_LEFT in answer["left_behind"]) is (not ends)
    assert hpk.may_hold_key(store.get(removal.job.id)) is (not ends)


def test_the_bell_names_the_key_that_an_uninstalled_apps_machine_may_keep(removal) -> None:
    notes: list[tuple] = []
    removal.state.notify = lambda *args, **_kwargs: notes.append(args)
    ha.ask_to_detach(removal.state.cloud_launch_store, "app1")
    assert _run(hosts.expire_hosts(removal.state)) == [removal.job.id]
    ((_kind, title, text),) = notes
    assert "Kiro API key may still be on" in title and ha.KEY_LEFT in text


def test_the_bell_rings_for_an_app_uninstalled_while_its_machine_is_detached(
    removal, monkeypatch
) -> None:
    notes: list[tuple] = []
    removal.state.notify = lambda *args, **_kwargs: notes.append(args)
    run = removal.lane.run

    def uninstalled_meanwhile(*args: Any, **kwargs: Any) -> Any:
        ha.ask_to_detach(removal.state.cloud_launch_store, "app1")
        return run(*args, **kwargs)

    monkeypatch.setattr(removal.lane, "run", uninstalled_meanwhile)
    _job, answer = _run(ha.detach(removal.state, removal.job))
    assert answer["key_left"] is True
    ((_kind, title, text),) = notes
    assert "Kiro API key may still be on" in title and ha.KEY_LEFT in text


def test_first_delivery_rechecks_the_choice_after_recording_the_host(removal, monkeypatch) -> None:
    from kiro_crew.cloud import pod_key_seam

    state, job = removal.state, removal.job
    job.attach.update(key_acknowledged=True, key_delivered=False)
    state.cloud_launch_store.save(job)
    removal.lane.reachable = True
    choice = {"key": KEY}
    monkeypatch.setattr(pod_key_seam, "has_pod_key_to_send", lambda: bool(choice["key"]))
    monkeypatch.setattr(pod_key_seam, "pod_key_to_send", lambda: choice["key"])
    note = ha.update_facts

    async def withdraw_before_write(state, job_id, facts):
        if facts.get("key_sent_at"):
            choice["key"] = ""
            await hpk.after_sign_in_change(state)
        return await note(state, job_id, facts)

    monkeypatch.setattr(ha, "update_facts", withdraw_before_write)
    answer = {"key_run": RUN, "key_public": seal.new_receiver()[1]}
    _run(hpk._send(state, job.id, "p1", removal.lane, answer))
    assert "key" not in removal.lane.verbs


def test_no_key_is_sent_to_a_machine_that_was_asked_to_go(removal, monkeypatch) -> None:
    from kiro_crew.cloud import pod_key_seam

    state, job = removal.state, removal.job
    job.attach.update(key_acknowledged=True, key_delivered=False)
    state.cloud_launch_store.save(job)
    removal.lane.reachable = True
    monkeypatch.setattr(pod_key_seam, "has_pod_key_to_send", lambda: True)
    monkeypatch.setattr(pod_key_seam, "pod_key_to_send", lambda: KEY)
    ha.ask_to_detach(state.cloud_launch_store, "app1")
    answer = {"key_run": RUN, "key_public": seal.new_receiver()[1]}
    _run(hpk._send(state, job.id, "p1", removal.lane, answer))
    assert "key" not in removal.lane.verbs


def test_first_contact_recovers_a_withdrawal_without_a_pending_mark(removal) -> None:
    removal.lane.reachable = True
    job = removal.job
    job.app_pods = ["p1"]
    removal.state.cloud_launch_store.save(job)
    assert not job.attach.get("key_remove_pending")
    state = SimpleNamespace(
        owner_id="o", cloud_launch_store=lj.LaunchJobStore(removal.state.cloud_launch_store.root)
    )
    sdk = hosts.AppHostsSDK("app1", http_app={"state": state})
    _run(sdk.pod(job.id, "status", "p1"))
    assert removal.lane.verbs == ["key_remove", "status"]
    assert not hpk.may_hold_key(state.cloud_launch_store.get(job.id))


def test_an_unread_mode_is_not_a_withdrawal(removal, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.cloud.pod_key_seam._pod_sign_in", lambda: None)
    sdk = hosts.AppHostsSDK("app1", http_app={"state": removal.state})
    with pytest.raises(hosts.AppHostRefused) as refused:
        _run(sdk.pod(removal.job.id, "restart", "p1"))
    assert refused.value.code == hpk.KEY_REMOVE_FAILED
    assert not removal.lane.verbs
    assert removal.state.cloud_launch_store.get(removal.job.id).attach["key_delivered"]


def test_reenabling_key_mode_does_not_erase_an_interrupted_withdrawal(removal, monkeypatch) -> None:
    from aiohttp import web

    from kiro_crew.cloud import pod_key_seam
    from kiro_crew.dashboard.handlers import pod_sign_in
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    choice = {"key_mode": False}

    async def save_choice(args, caller, *, owner):
        choice["key_mode"] = True
        return web.json_response({"ok": True})

    monkeypatch.setattr(pod_sign_in, "save_choice", save_choice)
    monkeypatch.setattr(
        pod_key_seam,
        "_pod_sign_in",
        lambda: SimpleNamespace(saved_mode=lambda: "api_key" if choice["key_mode"] else "host"),
    )
    monkeypatch.setattr(pod_key_seam, "has_pod_key_to_send", lambda: choice["key_mode"])
    actor = Actor(via="page", host_owner=True)
    status, _ = _run(kinds_pods.set_mode(removal.state, {"mode": "api_key"}, actor))
    assert status == 200
    removal.lane.reachable = True
    job = removal.state.cloud_launch_store.get(removal.job.id)
    assert job.attach["key_remove_pending"] is True
    assert not _run(hpk.pending_first(removal.state, job))
    # One try at the save, while the host is unreachable, and one when it is back.
    assert removal.lane.verbs == ["key_remove", "key_remove"]


def _saved_choice(monkeypatch: pytest.MonkeyPatch, *, key_mode: bool) -> dict:
    """The pod sign-in choice as a dict the stubbed route saves into."""
    from aiohttp import web

    from kiro_crew.cloud import pod_key_seam
    from kiro_crew.dashboard.handlers import pod_sign_in

    choice = {"key_mode": key_mode, "saves": 0}

    async def save_choice(args, caller, *, owner):
        choice["saves"] += 1
        choice["key_mode"] = args.get("mode") == "api_key"
        return web.json_response({"ok": True})

    monkeypatch.setattr(pod_sign_in, "save_choice", save_choice)
    monkeypatch.setattr(
        pod_key_seam,
        "_pod_sign_in",
        lambda: SimpleNamespace(saved_mode=lambda: "api_key" if choice["key_mode"] else "host"),
    )
    monkeypatch.setattr(pod_key_seam, "has_pod_key_to_send", lambda: choice["key_mode"])
    return choice


def _app2_holder(removal: Any) -> Any:
    async def attach() -> Any:
        other = await ha.create(
            removal.state,
            app="app2",
            destination="u@other.example.test",
            port=0,
            label="",
            facts={
                "user": "u",
                "hostname": "other.example.test",
                "resolved_port": 22,
                "install": "install-one",
            },
        )
        return await ha.update_facts(removal.state, other.id, {"key_delivered": True})

    return _run(attach())


def test_a_new_key_withdraws_the_one_it_replaces_from_every_holder(removal, monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    choice = _saved_choice(monkeypatch, key_mode=True)
    sent: list = []

    async def remove_on(state: Any, job: Any, **_kw: Any) -> str:
        sent.append(job.id)
        return ""

    monkeypatch.setattr(hpk, "remove_on", remove_on)
    actor = Actor(via="page", host_owner=True)
    args = {"mode": "api_key", "key": KEY}
    status, _ = _run(kinds_pods.set_mode(removal.state, args, actor))
    assert status == 200 and choice["saves"] == 1
    job = removal.state.cloud_launch_store.get(removal.job.id)
    assert job.attach["key_remove_pending"] is True
    assert sent == [removal.job.id]


def test_a_refused_key_replacement_marks_no_host_for_removal(removal, monkeypatch) -> None:
    from aiohttp import web

    from kiro_crew.dashboard.handlers import pod_sign_in
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    _saved_choice(monkeypatch, key_mode=True)

    async def refuse(args, caller, *, owner):
        return web.json_response({"code": "key_needs_owner", "error": "no"}, status=403)

    async def remove_on(state: Any, job: Any, **_kw: Any) -> str:
        raise AssertionError("a refused change must not touch the hosts")

    monkeypatch.setattr(pod_sign_in, "save_choice", refuse)
    monkeypatch.setattr(hpk, "remove_on", remove_on)
    actor = Actor(via="page", host_owner=False)
    status, _ = _run(kinds_pods.set_mode(removal.state, {"mode": "api_key", "key": KEY}, actor))
    assert status == 403
    job = removal.state.cloud_launch_store.get(removal.job.id)
    assert not job.attach.get("key_remove_pending")


def test_an_app_actor_sees_counts_not_other_apps_host_ids(removal, monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    _saved_choice(monkeypatch, key_mode=True)
    other = _app2_holder(removal)
    actor = Actor(via="tool", caller="app:app1", host_owner=False, app="app1")
    status, body = _run(kinds_pods.set_mode(removal.state, {"mode": "host"}, actor))
    assert status == 200
    text = json.dumps(body)
    assert other.id not in text and removal.job.id not in text
    assert body["attached_hosts"] == {"removed": 0, "pending": 2}


@pytest.mark.parametrize("verb", ["up", "restart"])
def test_a_pending_removal_runs_first_and_refuses_to_boot_while_it_fails(removal, verb) -> None:
    _run(hpk.after_sign_in_change(removal.state))
    removal.job = removal.state.cloud_launch_store.get(removal.job.id)
    removal.job.app_pods = ["p1"]
    removal.state.cloud_launch_store.save(removal.job)
    sdk = hosts.AppHostsSDK("app1", http_app={"state": removal.state})
    with pytest.raises(hosts.AppHostRefused) as refused:
        _run(sdk.pod(removal.job.id, verb, "p1", checkout="/x", commit="a" * 40))
    assert refused.value.code == hpk.KEY_REMOVE_FAILED
    assert removal.lane.verbs[-1] == "key_remove"
    removal.lane.reachable = True
    removal.lane.verbs.clear()
    fresh = removal.state.cloud_launch_store.get(removal.job.id)
    fresh.app_pods = ["p1"]
    removal.state.cloud_launch_store.save(fresh)
    _run(sdk.pod(removal.job.id, "status", "p1"))
    assert removal.lane.verbs == ["key_remove", "status"]
    view = hosts.host_view(removal.state.cloud_launch_store.get(removal.job.id))["attach"]
    assert view["key_remove_pending"] is False and view["key_delivered"] is False
    assert view["key_remove_error"] == ""


def test_a_detach_removes_the_key_first_and_says_when_it_could_not(removal) -> None:
    updated, info = _run(ha.detach(removal.state, removal.job))
    assert removal.lane.verbs[0] == "key_remove"
    assert info["key_left"] is True and ha.KEY_LEFT in info["left_behind"]
    assert updated.removed_at


@pytest.mark.parametrize("reachable", [True, False])
def test_removing_an_attached_host_that_holds_the_key_says_whether_it_went(
    removal, reachable
) -> None:
    removal.lane.reachable = reachable
    sdk = hosts.AppHostsSDK("app1", http_app={"state": removal.state})
    view = _run(sdk.remove(removal.job.id))
    assert removal.lane.verbs[0] == "key_remove"
    assert view["removal"] == "detach" and view["key_left"] is (not reachable)
    if reachable:
        assert ha.KEY_REMOVED in view["left_behind"] and ha.KEY_LEFT not in view["left_behind"]
    else:
        assert ha.KEY_LEFT in view["left_behind"] and ha.KEY_REMOVED not in view["left_behind"]
    rows = [r for r in removal.rows if r["operation"] == "hosts.pod.key_remove"]
    assert [r["outcome"] for r in rows] == ["allowed" if reachable else "failure"]


def test_removing_a_host_that_never_held_the_key_says_nothing_of_it(removal) -> None:
    removal.lane.reachable = True
    fresh = removal.state.cloud_launch_store.get(removal.job.id)
    fresh.attach = {**fresh.attach, "key_delivered": False}
    removal.state.cloud_launch_store.save(fresh)
    sdk = hosts.AppHostsSDK("app1", http_app={"state": removal.state})
    view = _run(sdk.remove(removal.job.id))
    assert view["key_left"] is False
    assert ha.KEY_REMOVED not in view["left_behind"] and ha.KEY_LEFT not in view["left_behind"]


@pytest.mark.parametrize(
    "key_state,started", [("", True), ("delivered", False), ("not_delivered", False)]
)
def test_a_status_starts_a_delivery_only_for_a_wait_still_open(
    removal, monkeypatch, key_state, started
) -> None:
    """The host keeps the phase ``key_wait`` a moment after a pack opened; a status read then
    must not start a second delivery (which would send a second pack)."""
    removal.lane.reachable = True
    fresh = removal.state.cloud_launch_store.get(removal.job.id)
    fresh.attach = {**fresh.attach, "key_delivered": False}
    fresh.app_pods = ["p1"]
    removal.state.cloud_launch_store.save(fresh)
    removal.lane.status = {"ok": True, "phase": "key_wait", "key_state": key_state, "pod": {}}
    seen: list[str] = []
    monkeypatch.setattr(hpk, "start_delivery", lambda state, job, name: seen.append(name))
    sdk = hosts.AppHostsSDK("app1", http_app={"state": removal.state})
    _run(sdk.pod(removal.job.id, "status", "p1"))
    assert seen == (["p1"] if started else [])


@pytest.mark.parametrize("key_state,sealed", [("", 1), ("delivered", 0)])
def test_a_delivery_seals_only_for_a_wait_still_open(removal, monkeypatch, key_state, sealed):
    """A status read in flight while the pack opened can start a second delivery: its own
    read finds the wait closed and it seals nothing."""
    removal.lane.reachable = True
    removal.lane.status = {
        "ok": True,
        "phase": "key_wait",
        "key_state": key_state,
        "key_run": RUN,
        "key_public": "A" * 43,
        "pod": {},
    }
    seen: list[dict] = []

    async def _send(state: Any, job_id: str, name: str, transport: Any, answer: dict) -> None:
        seen.append(answer)

    monkeypatch.setattr(hpk, "_send", _send)
    _run(hpk._deliver(removal.state, removal.job.id, "p1"))
    assert len(seen) == sealed


# ── the withdrawal's records ──


def _keyed(removal: Any, monkeypatch: pytest.MonkeyPatch, key: str) -> dict:
    """Pods sign in with *key* (``choice["key"]``, ``""`` for none) in mode ``api_key``."""
    from kiro_crew.cloud import pod_key_seam

    choice = {"key": key, "mode": "api_key"}
    monkeypatch.setattr(
        pod_key_seam, "_pod_sign_in", lambda: SimpleNamespace(saved_mode=lambda: choice["mode"])
    )
    monkeypatch.setattr(pod_key_seam, "pod_key_to_send", lambda: choice["key"])
    monkeypatch.setattr(pod_key_seam, "has_pod_key_to_send", lambda: bool(choice["key"]))
    job = removal.state.cloud_launch_store.get(removal.job.id)
    job.attach.update(key_acknowledged=True, key_delivered=False)
    removal.state.cloud_launch_store.save(job)
    removal.lane.reachable = True
    return choice


def _deliver_key(removal: Any) -> None:
    answer = {"key_run": RUN, "key_public": seal.new_receiver()[1]}
    _run(hpk._send(removal.state, removal.job.id, "p1", removal.lane, answer))
    assert removal.lane.verbs.count("key") == 1
    removal.lane.verbs.clear()


def _unreadable_record(removal: Any) -> None:
    (removal.state.cloud_launch_store.root / "0123456789ab.json").write_text("{", "utf-8")


def test_reenabling_key_mode_is_refused_while_a_launch_record_cannot_be_read(
    removal, monkeypatch
) -> None:
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    choice = _saved_choice(monkeypatch, key_mode=False)
    _unreadable_record(removal)
    actor = Actor(via="page", host_owner=True)
    status, body = _run(kinds_pods.set_mode(removal.state, {"mode": "api_key"}, actor))
    assert (status, body["code"]) == (503, kinds_pods.RECORD_UNREADABLE)
    assert choice["saves"] == 0 and not removal.lane.verbs
    job = removal.state.cloud_launch_store.get(removal.job.id)
    assert not job.attach.get("key_remove_pending")


def test_a_withdrawal_names_the_launch_records_it_could_not_mark(removal, monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    _saved_choice(monkeypatch, key_mode=True)
    _unreadable_record(removal)
    actor = Actor(via="page", host_owner=True)
    status, body = _run(kinds_pods.set_mode(removal.state, {"mode": "host"}, actor))
    assert status == 200
    assert body["attached_hosts"]["unreadable"] == ["0123456789ab"]


def test_a_key_replaced_outside_the_dashboard_comes_off_at_the_next_contact(
    removal, monkeypatch
) -> None:
    choice = _keyed(removal, monkeypatch, KEY)
    _deliver_key(removal)
    choice["key"] = "ksk_" + synth(40, seed=32)  # the command line, or .env by hand
    job = removal.state.cloud_launch_store.get(removal.job.id)
    assert _run(hpk.pending_first(removal.state, job)) == ""
    assert removal.lane.verbs == ["key_remove"]
    assert not hpk.may_hold_key(removal.state.cloud_launch_store.get(removal.job.id))


def test_a_mode_switched_away_and_back_leaves_what_the_next_up_sends(removal, monkeypatch) -> None:
    choice = _keyed(removal, monkeypatch, KEY)
    _deliver_key(removal)
    choice["mode"] = "host"
    choice["mode"] = "api_key"  # both with no contact, e.g. from the command line
    job = removal.state.cloud_launch_store.get(removal.job.id)
    assert _run(hpk.pending_first(removal.state, job)) == ""
    assert not removal.lane.verbs
    assert hpk.carry(job).send is True


def test_a_choice_saved_right_after_a_withdrawal_does_not_cancel_its_removal(
    removal, monkeypatch
) -> None:
    from kiro_crew.owner_actions import kinds_pods
    from kiro_crew.owner_actions.model import Actor

    choice = _saved_choice(monkeypatch, key_mode=True)

    class _ThenKeyModeAgain:
        """The lock, and another request that turns key mode on the moment it goes."""

        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_exc: Any) -> None:
            choice["key_mode"] = True

    monkeypatch.setattr(kinds_pods, "_CHANGE", _ThenKeyModeAgain())
    actor = Actor(via="page", host_owner=True)
    status, body = _run(kinds_pods.set_mode(removal.state, {"mode": "host"}, actor))
    assert status == 200
    assert body["attached_hosts"] == {"removed": [], "pending": [removal.job.id]}
    assert removal.lane.verbs == ["key_remove"]


def test_an_unreadable_config_is_not_a_withdrawal(removal, monkeypatch, tmp_path) -> None:
    from kiro_crew.cloud import pod_key_seam

    monkeypatch.setattr(pod_key_seam, "_pod_sign_in", _REAL_POD_SIGN_IN)
    (tmp_path / "home" / "config.json").write_text("{not json", "utf-8")
    removal.lane.reachable = True
    assert _run(hpk.pending_first(removal.state, removal.job)) == hpk.MODE_UNREADABLE_NOTE
    assert not removal.lane.verbs
    assert hpk.may_hold_key(removal.state.cloud_launch_store.get(removal.job.id))


def test_a_removal_decided_before_a_newer_delivery_leaves_that_key(removal, monkeypatch) -> None:
    _keyed(removal, monkeypatch, KEY)
    job = removal.state.cloud_launch_store.get(removal.job.id)
    job.attach.update(key_delivered=True)
    removal.state.cloud_launch_store.save(job)
    marked = hpk.mark_for_removal

    async def then_met(state: Any, **kw: Any) -> Any:
        found = await marked(state, **kw)
        # Meanwhile another removal met the obligation and the key was delivered again.
        store = state.cloud_launch_store
        fresh = store.get(removal.job.id)
        fresh.attach.update(key_remove_pending=False, key_delivered=True)
        store.save(fresh)
        return found

    monkeypatch.setattr(hpk, "mark_for_removal", then_met)
    _run(hpk.remove_everywhere(removal.state))
    assert "key_remove" not in removal.lane.verbs
    assert removal.state.cloud_launch_store.get(removal.job.id).attach["key_delivered"] is True


def test_a_removal_the_record_could_not_keep_is_not_reported_done(removal, monkeypatch) -> None:
    removal.lane.reachable = True
    path = removal.state.cloud_launch_store.root / f"{removal.job.id}.json"
    run = removal.lane.run

    def torn_meanwhile(*args: Any, **kwargs: Any) -> Any:
        path.write_text("{", "utf-8")
        return run(*args, **kwargs)

    monkeypatch.setattr(removal.lane, "run", torn_meanwhile)
    assert _run(hpk.remove_on(removal.state, removal.job))
    assert removal.lane.verbs == ["key_remove"]


def test_a_clean_that_took_the_key_says_so_on_the_record(removal) -> None:
    lane, store = removal.lane, removal.state.cloud_launch_store
    lane.reachable = lane.building = lane.stuck = True
    removal.job.app_pods = ["p1"]
    store.save(removal.job)
    _job, answer = _run(ha.detach(removal.state, removal.job, clean=True))
    assert answer["cleaned"] is True and answer["key_left"] is False
    facts = store.get(removal.job.id).attach
    assert facts["key_remove_pending"] is False and facts["key_delivered"] is False


def test_the_record_that_names_a_holder_is_on_disk_before_the_key_goes(
    removal, monkeypatch
) -> None:
    _keyed(removal, monkeypatch, KEY)
    store = removal.state.cloud_launch_store
    save = store.save
    holders: list[bool] = []

    def watched(job: Any, *, durable: bool = False) -> None:
        if job.attach.get("key_sent_at"):
            holders.append(durable)
        save(job, durable=durable)

    monkeypatch.setattr(store, "save", watched)
    _deliver_key(removal)
    assert holders and all(holders)


# ── an up of a pod that already runs ──


def test_an_already_running_pod_reports_its_own_delivery_not_the_hosts_key(
    host_job, monkeypatch
) -> None:
    """Pod A booted signed out; pod B's delivery later saved the key on the host."""
    monkeypatch.setattr(host_job, "prepare", lambda: None)
    monkeypatch.setattr(host_job, "unit_active", lambda name: False)
    monkeypatch.setattr(host_job.job_up, "serving", lambda j, name: ({"status": "up"}, "a" * 40))
    monkeypatch.setattr(job_key, "has_key", lambda crew: True)
    args = ["pa", "a" * 40, "github", "0", "0", "-", hps.REPO_URL, "-", "main", "-"]
    host_job.write_state("pa", phase="up", key_state=job_key.NOT_DELIVERED)
    answer = host_job.start(args)
    assert answer["outcome"] == "already_running"
    assert answer["key_state"] == job_key.NOT_DELIVERED and answer["key_saved"] is True
    host_job.write_state("pa", key_state=job_key.DELIVERED)
    assert host_job.start(args)["key_state"] == job_key.DELIVERED
    monkeypatch.setattr(job_key, "has_key", lambda crew: False)
    assert host_job.start(args)["key_saved"] is False


@pytest.mark.parametrize(
    ("answer", "delivered"),
    [
        ({"key_state": "", "key_saved": True}, False),
        ({"key_state": job_key.NOT_DELIVERED}, False),
        ({"key_state": job_key.DELIVERED, "key_saved": True}, True),
        ({"key_state": job_key.DELIVERED, "key_saved": False}, False),
        ({"key_state": job_key.DELIVERED}, False),
    ],
)
def test_an_already_running_up_says_signed_in_only_for_this_pods_delivery(
    answer, delivered
) -> None:
    from kiro_crew.apps import host_pods_sdk as hp

    carry = hpk.Carry(True, hpk.KEY_PENDING, hpk.KEY_PENDING_NOTE)
    view = hp._up_sign_in(None, None, "pa", carry, "already_running", answer)
    assert view["key_delivered"] is delivered
    assert view["sign_in_code"] == ("" if delivered else hpk.KEY_NOT_CARRIED)


@pytest.mark.parametrize(
    ("answer", "delivered", "note"),
    [
        ({"key_state": job_key.DELIVERED, "key_saved": True}, True, hpk.KEY_DELIVERED_NOTE),
        ({"key_state": job_key.DELIVERED, "key_saved": False}, False, hpk.KEY_WITHDRAWN_NOTE),
        ({"key_state": job_key.DELIVERED}, False, hpk.KEY_WITHDRAWN_NOTE),
        ({"phase": "up", "key_state": "", "key_saved": True}, False, hpk.KEY_NOT_CARRIED_NOTE),
    ],
)
def test_a_status_says_signed_in_only_while_the_host_still_holds_the_key(
    answer, delivered, note
) -> None:
    """``key_state`` is the pod's delivery history; a key withdrawn since (a restart after
    the owner took it off) signs nobody in, as the host's ``pod up`` decides."""
    seen = hpk.status_sign_in(answer)
    assert seen["key_delivered"] is delivered and seen["sign_in_note"] == note
    carry = hpk.Carry(True, hpk.KEY_PENDING, hpk.KEY_PENDING_NOTE)
    from kiro_crew.apps import host_pods_sdk as hp

    if answer.get("key_state") == job_key.DELIVERED:
        view = hp._up_sign_in(None, None, "pa", carry, "already_running", answer)
        assert view["key_delivered"] is delivered and view["sign_in_note"] == note


# ── a running pod after a withdrawal ──


@pytest.mark.parametrize(
    ("boot", "delivered", "code"),
    [("api_key", True, hpk.KEY_HELD_UNTIL_RESTART), ("none", False, hpk.KEY_NOT_CARRIED)],
)
def test_a_running_pod_that_booted_with_a_withdrawn_key_still_holds_it(
    boot, delivered, code
) -> None:
    """The removal takes the key off the host and changes the next boot, not the running
    pod: its last boot's record says whether it still holds the key."""
    from kiro_crew.apps import host_pods_sdk as hp

    answer = {
        "phase": "up",
        "key_state": job_key.DELIVERED,
        "key_saved": False,
        "pod": {"status": "up", "sign_in": boot},
    }
    seen = hpk.status_sign_in(answer)
    assert seen["key_delivered"] is delivered and seen["sign_in_code"] == code
    carry = hpk.Carry(True, hpk.KEY_PENDING, hpk.KEY_PENDING_NOTE)
    view = hp._up_sign_in(None, None, "pa", carry, "already_running", answer)
    assert view["key_delivered"] is delivered and view["sign_in_code"] == code


@pytest.mark.parametrize(("saved", "code"), [(False, hpk.KEY_HELD_UNTIL_RESTART), (True, "")])
def test_a_running_key_pod_whose_delivery_history_a_rebuild_blanked_still_holds_it(
    saved, code
) -> None:
    answer = {"phase": "up", "pod": {"sign_in": "api_key"}, "key_state": "", "key_saved": saved}
    seen = hpk.status_sign_in(answer)
    assert seen["key_delivered"] is True and seen["sign_in_code"] == code


def test_a_pod_that_booted_signed_out_is_not_signed_in_by_another_pods_key(
    host_job, monkeypatch
) -> None:
    """Pod A's key was withdrawn and A restarted signed out; key sign-in came back and pod
    B received the key on the same host. A's answer says signed out, B's says the key."""
    from kiro_crew.apps import host_pods_sdk as hp

    boots = {"pa": "none", "pb": "api_key"}
    monkeypatch.setattr(host_job, "prepare", lambda: None)
    monkeypatch.setattr(host_job, "unit_active", lambda name: False)
    monkeypatch.setattr(
        host_job.job_up,
        "serving",
        lambda j, name: ({"status": "up", "sign_in": boots[name]}, "a" * 40),
    )
    monkeypatch.setattr(job_key, "has_key", lambda crew: True)
    carry = hpk.Carry(True, hpk.KEY_PENDING, hpk.KEY_PENDING_NOTE)
    for name, delivered in (("pa", False), ("pb", True)):
        host_job.write_state(name, phase="up", key_state=job_key.DELIVERED)
        args = [name, "a" * 40, "github", "0", "0", "-", hps.REPO_URL, "-", "main", "-"]
        answer = host_job.start(args)
        assert answer["key_saved"] is True and answer["pod"]["sign_in"] == boots[name]
        assert hpk.status_sign_in(answer)["key_delivered"] is delivered
        view = hp._up_sign_in(None, None, name, carry, "already_running", answer)
        assert view["key_delivered"] is delivered


# ── B1: a boot that recorded no sign-in mode ──


@pytest.mark.parametrize("saved", [True, False])
def test_a_running_pod_whose_boot_recorded_no_mode_reports_only_the_delivery(saved) -> None:
    from kiro_crew.apps import host_pods_sdk as hp

    answer = {
        "phase": "up",
        "key_state": job_key.DELIVERED,
        "key_saved": saved,
        "pod": {"status": "up"},
    }
    seen = hpk.status_sign_in(answer)
    assert seen["sign_in_code"] == hpk.KEY_BOOT_UNRECORDED
    assert seen["key_delivered"] is True and seen["sign_in_note"] != hpk.KEY_DELIVERED_NOTE
    carry = hpk.Carry(True, hpk.KEY_PENDING, hpk.KEY_PENDING_NOTE)
    view = hp._up_sign_in(None, None, "pa", carry, "already_running", answer)
    assert view["sign_in_code"] == hpk.KEY_BOOT_UNRECORDED


# ── KDD3: a removal ends every pod's earlier delivery ──


def test_a_later_delivery_to_another_pod_does_not_revive_a_withdrawn_one(host_job) -> None:
    crew = job_key.crew_dir(host_job)
    assert job_key.save_key(crew, KEY) == ""
    host_job.write_state("pa", phase="provisioning", key_state=job_key.DELIVERED)
    job_key.remove(host_job)
    # Key sign-in came back and pod pb received the key on the same host.
    assert job_key.save_key(crew, KEY) == ""
    host_job.write_state("pb", key_state=job_key.DELIVERED)
    with job_key.up_sign_in(host_job, "pa") as mode:
        assert mode == job_key.SIGN_IN_FLAG_NONE
    state = host_job.read_state("pa")
    assert (state["key_state"], state["key_error"]) == (job_key.NOT_DELIVERED, "key_removed")
    seen = hpk.status_sign_in({**state, "key_saved": True})
    assert seen["key_delivered"] is False and seen["sign_in_note"] == hpk.KEY_WITHDRAWN_NOTE


# ── KDD4: no pack for a wait whose worker is gone or whose deadline passed ──


def _waiting(host_job: Any, name: str = "p1") -> Path:
    host_job.write_state(name, phase="key_wait", key_run=RUN, key_python=sys.executable)
    private = Path(host_job.pod_dir(name)) / job_key.PRIVATE_LEAF
    private.write_bytes(b"x" * 32)
    return private


@pytest.mark.parametrize("why", ["worker_gone", "deadline_passed"])
def test_a_terminated_wait_takes_no_pack(host_job, monkeypatch, why) -> None:
    private = _waiting(host_job)
    if why == "deadline_passed":
        monkeypatch.setattr(host_job, "liveness", lambda name, state: (state, True))
        late = time.monotonic() - host_job.PHASE_SECS["key_wait"] - 60
        host_job.write_state("p1", phase_mono=late)
    monkeypatch.setattr(sys, "stdin", io.StringIO("A" * 80 + "\n"))
    with pytest.raises(host_job.JobError) as refused:
        job_key.deliver(host_job, "p1", RUN)
    assert refused.value.code == job_key.NOT_WAITING and private.exists()


def test_a_wall_clock_step_refuses_no_delivery_in_time(host_job, monkeypatch) -> None:
    _waiting(host_job)
    monkeypatch.setattr(host_job, "liveness", lambda name, state: (state, True))
    stepped = time.time() - host_job.PHASE_SECS["key_wait"] - 60
    host_job.write_state("p1", phase_at=stepped)
    monkeypatch.setattr(sys, "stdin", io.StringIO("A" * 80 + "\n"))
    with pytest.raises(host_job.JobError) as refused:
        job_key.deliver(host_job, "p1", RUN)
    # The pack is not one the helper opens: the refusal is the helper's, not the wait's.
    assert refused.value.code != job_key.NOT_WAITING


def test_a_stop_of_the_job_during_the_wait_is_not_a_failed_helper(host_job, monkeypatch) -> None:
    def stopped(*_args: Any, **_kwargs: Any) -> None:
        raise host_job.JobError("job_stopped", "")

    host_job.write_state("p1", phase="provisioning")
    monkeypatch.setattr(host_job, "run", stopped)
    with pytest.raises(host_job.JobError) as error:
        job_key.wait(host_job, "p1", sys.executable)
    assert error.value.code == "job_stopped"
    assert not host_job.read_state("p1").get("key_state")


# ── KDD5: a private half that cannot be deleted ──


def _unlink_fails_for(monkeypatch: pytest.MonkeyPatch, leaf: str) -> None:
    real = os.unlink

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if os.path.basename(os.fspath(path)) == leaf:
            raise PermissionError(13, "read-only", os.fspath(path))
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)


def test_a_private_half_that_cannot_be_deleted_refuses_the_pack(
    tmp_path, monkeypatch, capsys
) -> None:
    folder, crew = tmp_path / "pods" / "p1", tmp_path / "crew"
    _, made = _in_process(monkeypatch, capsys, "receive", str(folder))
    pack = seal.seal(
        seal.pod_pack(KEY, "api_key", run=RUN, pod="p1", public=made["public"]), made["public"]
    )
    _unlink_fails_for(monkeypatch, job_key.PRIVATE_LEAF)
    args = ("open", str(folder), "p1", RUN, str(crew))
    assert _in_process(monkeypatch, capsys, *args, stdin=pack) == (
        1,
        {"ok": False, "code": job_key.NOT_WAITING},
    )
    assert not (crew / ".env").exists()


def test_a_removal_that_cannot_delete_a_private_half_fails(host_job, monkeypatch) -> None:
    _waiting(host_job)
    _unlink_fails_for(monkeypatch, job_key.PRIVATE_LEAF)
    with pytest.raises(host_job.JobError) as failed:
        job_key.remove(host_job)
    assert failed.value.code == job_key.SAVE_FAILED


# ── KDD6: the delivery's narrow read ──


def test_the_wait_read_carries_no_pod_text(host_job, monkeypatch) -> None:
    monkeypatch.setattr(host_job, "liveness", lambda name, state: (state, True))
    host_job.write_state(
        "p1",
        phase="key_wait",
        key_run=RUN,
        key_public="P" * 43,
        error="the pod said something",
        log_tail="a line of the pod's log",
    )
    answer = host_job.dispatch("key_status", ["p1"])
    assert answer == {"phase": "key_wait", "key_state": "", "key_run": RUN, "key_public": "P" * 43}
    assert "key_status p1" in hps.script("key_status", "p1", files=hps.ATTACHED_JOB_FILES)
    with pytest.raises(hps.ScriptRefused):
        hps.script("key_status", "p1")


def test_the_delivery_polls_the_wait_read_not_status(monkeypatch) -> None:
    from kiro_crew.cloud import host_pod_transport as tr

    asked: list[str] = []

    def run_verb(_transport: Any, verb: str, *args: str, **_kw: Any) -> dict:
        asked.append(verb)
        return {"phase": "key_wait", "key_state": "", "key_run": RUN, "key_public": "P" * 43}

    monkeypatch.setattr(tr, "run_verb", run_verb)
    answer = _run(hpk._waiting(object(), "p1"))
    assert answer["key_run"] == RUN and asked == ["key_status"]


# ── KDD7: a receive helper that cannot start ──


def test_a_receive_helper_that_cannot_start_lets_the_pod_go_up_signed_out(
    host_job, monkeypatch
) -> None:
    def stuck(*_args: Any, **_kwargs: Any) -> Any:
        raise host_job.JobError("timed_out", "the helper took too long")

    monkeypatch.setattr(host_job, "run", stuck)
    host_job.write_state("p1", phase="provisioning")
    job_key.wait(host_job, "p1", sys.executable)
    state = host_job.read_state("p1")
    assert (state["key_state"], state["key_error"]) == (
        job_key.NOT_DELIVERED,
        job_key.PYTHON_UNUSABLE,
    )


# ── KDD1: a withdrawal and a detach of one host ──


def test_a_withdrawal_leaves_a_host_a_detach_marked_to_that_detach(removal) -> None:
    removal.lane.reachable = True
    store = removal.state.cloud_launch_store
    store.update(removal.job.id, lambda job: setattr(job, "removal_requested_at", time.time()))
    assert _run(hpk.remove_on(removal.state, removal.job)) == hpk.DETACH_PENDING_NOTE
    assert "key_remove" not in removal.lane.verbs
    assert _run(hpk.remove_on(removal.state, removal.job, detaching=True)) == ""
    assert removal.lane.verbs == ["key_remove"]


def test_a_record_that_cannot_be_read_confirms_no_removal(removal, monkeypatch) -> None:
    async def unread(*_args: Any) -> None:
        return None

    monkeypatch.setattr(hpk, "_fresh", unread)
    assert _run(hpk.remove_on(removal.state, removal.job)) == hpk.RECORD_UNREADABLE_NOTE
    assert "key_remove" not in removal.lane.verbs


def test_the_detachs_removal_waits_for_one_under_way(removal) -> None:
    removal.lane.reachable = True
    state, job = removal.state, removal.job

    async def go() -> None:
        lock = hpk._key_lock(state, job.id)
        await lock.acquire()  # a removal under way holds it
        detach = asyncio.ensure_future(hpk.remove_on(state, job, detaching=True))
        try:
            await until_parked(lock)
            assert "key_remove" not in removal.lane.verbs
        finally:
            lock.release()
        assert await detach == ""

    _run(go())
    assert removal.lane.verbs == ["key_remove"]


# ── KDD2: a key the folder holds, whoever left it ──


def test_a_key_a_preflight_finds_is_taken_off_by_a_withdrawal(removal, host_job) -> None:
    assert job_key.save_key(job_key.crew_dir(host_job), KEY) == ""
    assert job_key.folder_holds_key(host_job) is True
    assert ha.read_preflight({"key_found": True})["key_found"] is True
    state, store = removal.state, removal.state.cloud_launch_store
    job = removal.job
    job.attach = {"user": "u", "hostname": "h.example.test", "install": "install-one"}
    store.save(job)
    assert not hpk.may_hold_key(store.get(job.id))
    facts = ha.preflight_facts({"ok": True, "reached": True, "key_found": True})
    assert facts["key_found"] is True and "key_found" not in facts["preflight"]
    _run(ha.update_facts(state, job.id, facts))
    removal.lane.reachable = True
    assert _run(hpk.after_sign_in_change(state)) == {"removed": [job.id], "pending": []}
    assert removal.lane.verbs == ["key_remove"]
    assert not hpk.may_hold_key(store.get(job.id))


def test_the_probe_names_a_key_in_the_folder(host_job, monkeypatch) -> None:
    assert job_key.folder_holds_key(host_job) is False
    assert job_key.save_key(job_key.crew_dir(host_job), KEY) == ""
    assert job_key.folder_holds_key(host_job) is True
    monkeypatch.delenv("KCHP_CONFINE")
    assert job_key.folder_holds_key(host_job) is False
