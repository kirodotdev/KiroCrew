"""Unit tests for the durable cloud launch-job model (cloud/launch_job.py).

No AWS: the launch engine is a configurable fake, so these exercise the state
machine, disk durability, and the device-code / cancel / failure paths.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.cloud import launch_job as lj


class FakeHandle:
    def __init__(self, *, already=False, url="", code="", ports=None, signed=True, on_wait=None):
        self.already_logged_in = already
        self.url = url
        self.code = code
        self.ports = ports or []
        self._signed = signed
        self._on_wait = on_wait
        self.closed = False

    def wait(self, cancel: threading.Event) -> bool:
        if self._on_wait is not None:
            self._on_wait(cancel)
        return self._signed

    def close(self) -> None:
        self.closed = True


class FakeEngine:
    """Records calls; each step is individually configurable to raise/return."""

    def __init__(
        self,
        *,
        handle=None,
        preflight_exc=None,
        provision_exc=None,
        register_exc=None,
        teardown_exc=None,
        teardown_confirms=True,
    ):
        self.handle = handle or FakeHandle(already=True)
        self.preflight_exc = preflight_exc
        self.provision_exc = provision_exc
        self.register_exc = register_exc
        self.teardown_exc = teardown_exc
        self.teardown_confirms = teardown_confirms
        self.calls: list = []

    def teardown(self, *, tag, profile, region):
        self.calls.append(("teardown", tag))
        if self.teardown_exc:
            raise self.teardown_exc
        return self.teardown_confirms

    def preflight(self, profile, region):
        self.calls.append(("preflight", profile, region))
        if self.preflight_exc:
            raise self.preflight_exc

    def provision(self, *, tag, size_key, profile, region):
        self.calls.append(("provision", tag, size_key))
        if self.provision_exc:
            raise self.provision_exc
        return "i-0abc123456789def0"

    def begin_signin(self, *, instance_id, profile, region):
        self.calls.append(("begin_signin", instance_id))
        return self.handle

    def register(self, *, instance_id, tag, profile, region):
        self.calls.append(("register", instance_id, tag))
        if self.register_exc:
            raise self.register_exc


def _store(tmp_path):
    return lj.LaunchJobStore(root=tmp_path / "launch-jobs")


class TestStoreDurability:
    def test_create_persists_and_fresh_store_sees_it(self, tmp_path):
        s1 = _store(tmp_path)
        job = s1.create(profile="dev", region="us-east-1", size_key="balanced")
        assert job.status == lj.PENDING
        # A brand-new store instance reading the same root sees it (survives restart).
        s2 = lj.LaunchJobStore(root=s1.root)
        loaded = s2.get(job.id)
        assert loaded is not None
        assert loaded.size_key == "balanced"
        assert [st.key for st in loaded.steps] == [
            lj.STEP_PREFLIGHT,
            lj.STEP_PROVISION,
            lj.STEP_SIGNIN,
            lj.STEP_CONNECT,
        ]

    def test_create_rejects_unknown_size(self, tmp_path):
        with pytest.raises(KeyError):
            _store(tmp_path).create(profile="dev", region="us-east-1", size_key="nope")

    def test_get_retries_a_transient_read_error(self, tmp_path, monkeypatch):
        # A concurrent save() replaces the file via os.replace; on Windows a read
        # colliding with the in-progress replace raises a sharing violation (OSError).
        # get() must retry so list() never silently drops an in-flight job. (POSIX
        # replace is atomic and reads never error, so this path is Windows-only.)
        import pathlib

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        real_read = pathlib.Path.read_text
        calls = {"n": 0}

        def flaky(self, *a, **k):
            if str(self).endswith(f"{job.id}.json") and calls["n"] < 2:
                calls["n"] += 1
                raise OSError("simulated Windows sharing violation")
            return real_read(self, *a, **k)

        monkeypatch.setattr(pathlib.Path, "read_text", flaky)
        got = s.get(job.id)
        assert got is not None and got.id == job.id
        assert calls["n"] == 2  # it retried past the two transient failures

    def test_round_trip_preserves_signin_prompt(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.signin = lj.SigninPrompt(url="https://x/verify", code="BQTZ-XKFD", ports=[54123])
        job.status = lj.AWAITING_SIGNIN
        s.save(job)
        back = lj.LaunchJobStore(root=s.root).get(job.id)
        assert back.status == lj.AWAITING_SIGNIN
        assert back.signin.code == "BQTZ-XKFD"
        assert back.signin.ports == [54123]

    def test_list_and_delete(self, tmp_path):
        s = _store(tmp_path)
        a = s.create(profile="dev", region="us-east-1", size_key="light")
        s.create(profile="dev", region="us-east-1", size_key="power")
        assert len(s.list()) == 2
        assert s.delete(a.id) is True
        assert s.get(a.id) is None
        assert len(s.list()) == 1

    def test_delete_forgets_the_job_in_memory_too(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="light")
        s.keep_request(job.id, "cancel_requested")
        s.keep_removal_request(job.id, 1000.0)
        assert s.delete(job.id) is True
        for held in (s._owned, s._requests, s._removals, s._removed):
            assert job.id not in held

    def test_bad_job_id_cannot_escape_store(self, tmp_path):
        s = _store(tmp_path)
        assert s.get("../etc/passwd") is None
        assert s.delete("../../x") is False
        # A charset-valid but over-long id must be rejected BEFORE any filesystem
        # access — otherwise Path.exists() raises ENAMETOOLONG (HTTP 500) instead of a
        # clean not-found. get() maps the ValueError to None; _path raises it.
        huge = "a" * 300
        assert s.get(huge) is None
        with pytest.raises(ValueError):
            s._path(huge)


class TestRunLaunch:
    def test_happy_path_already_signed_in(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(handle=FakeHandle(already=True))
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.DONE
        assert out.instance_id == "i-0abc123456789def0"
        assert out.tag.startswith("kc-")
        assert all(st.state == lj.STEP_DONE for st in out.steps)
        assert out.signin_detected is True
        assert [c[0] for c in eng.calls] == ["preflight", "provision", "begin_signin", "register"]
        # Persisted terminal state is visible to a fresh reader.
        assert lj.LaunchJobStore(root=s.root).get(job.id).status == lj.DONE

    def test_a_fallback_network_is_on_the_provision_step_before_the_stack(
        self, tmp_path, monkeypatch
    ):
        # The dashboard card names the VPC the launcher picked by itself while the
        # stack is created, through the real engine's provision.
        from kiro_crew.cloud import launch_engine as le

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-2", size_key="balanced")
        mid_deploy = {}

        def fake_deploy(**kw):
            kw["on_network_fallback"]("No default VPC in us-east-2, so ...")
            mid_deploy["detail"] = s.get(job.id).step(lj.STEP_PROVISION).detail
            return SimpleNamespace(instance_id="i-0abc")

        monkeypatch.setattr(le.ec2, "deploy", fake_deploy)
        monkeypatch.setattr(le.sizes, "get_tier", lambda k: SimpleNamespace(key=k))
        eng = le.RealLaunchEngine()
        eng.preflight = lambda profile, region: None
        eng.begin_signin = lambda **kw: FakeHandle(already=True)
        eng.register = lambda **kw: None

        out = lj.run_launch(job, s, eng)

        # The sub-step the engine reports first sits on its own line below it.
        assert mid_deploy["detail"] == "No default VPC in us-east-2, so ...\n" + le.SUBSTEP_CREATING
        assert out.status == lj.DONE

    def test_the_fallback_and_the_sub_step_share_the_provision_detail(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-2", size_key="balanced")
        mid = []

        class ProgressEngine(FakeEngine):
            def provision(
                self, *, tag, size_key, profile, region, on_network_fallback, on_progress
            ):
                on_network_fallback("No default VPC in us-east-2, so ...")
                on_progress("Creating the instance…")
                mid.append(s.get(job.id).step(lj.STEP_PROVISION))
                on_progress("Installing Kiro Crew on the instance…")
                mid.append(s.get(job.id).step(lj.STEP_PROVISION))
                return "i-0abc123456789def0"

        out = lj.run_launch(job, s, ProgressEngine())

        assert [(st.state, st.detail) for st in mid] == [
            (lj.STEP_ACTIVE, "No default VPC in us-east-2, so ...\nCreating the instance…"),
            (
                lj.STEP_ACTIVE,
                "No default VPC in us-east-2, so ...\nInstalling Kiro Crew on the instance…",
            ),
        ]
        assert out.step(lj.STEP_PROVISION).detail == "i-0abc123456789def0"
        assert out.status == lj.DONE

    def test_verified_identity_mismatch_registers_then_fails_not_done(self, tmp_path):
        """A refused sign-in (the box holds a session for a DIFFERENT identity
        than the pinned target -- ordinary on a re-launch onto a reused stack) is
        neither "already signed in" nor the benign no-URL case. The crew must
        still be registered (visible, so ``cloud logout`` is reachable and it is
        not a billing ghost), but the job ends FAILED with the refusal, never
        DONE with a dead-end "sign in from the dashboard"."""
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        handle = FakeHandle(already=False, url="")
        handle.error = "the instance is signed in to a different Kiro identity than X; run logout"
        eng = FakeEngine(handle=handle)
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.FAILED
        assert out.error.startswith("the instance is signed in to a different Kiro identity")
        assert out.signin_detected is False
        assert out.step(lj.STEP_SIGNIN).state == lj.STEP_FAILED
        assert out.step(lj.STEP_SIGNIN).detail == handle.error
        # Registered anyway -- the recovery needs the crew to exist in the hub.
        assert out.step(lj.STEP_CONNECT).state == lj.STEP_DONE
        assert [c[0] for c in eng.calls] == ["preflight", "provision", "begin_signin", "register"]
        assert handle.closed is True
        assert lj.LaunchJobStore(root=s.root).get(job.id).status == lj.FAILED

    def test_real_handle_carries_the_prompt_error(self, monkeypatch):
        """``_RealSigninHandle`` must expose ``prompt.error``: dropping it is what
        let a verified mismatch masquerade as the no-URL case."""
        from kiro_crew.cloud import launch_engine as le
        from kiro_crew.cloud.login import LoginPrompt

        refused = LoginPrompt(error="the instance is signed in to a different Kiro identity")
        monkeypatch.setattr(le.login, "start_device_login", lambda *a, **k: refused)
        h = le._RealSigninHandle("i-0abc123456789def0", "dev", "us-east-1")
        assert h.error == refused.error
        assert h.already_logged_in is False and h.url == ""
        ok = LoginPrompt(url="https://example.com/device", code="ABCD-EFGH")
        monkeypatch.setattr(le.login, "start_device_login", lambda *a, **k: ok)
        assert le._RealSigninHandle("i-0abc123456789def0", "dev", "us-east-1").error == ""

    def test_device_code_awaiting_then_signed(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        seen = {}

        def on_wait(_cancel):
            # While the human is approving, the on-disk job must be AWAITING_SIGNIN
            # with the code visible — that is what the UI renders across a reload.
            mid = lj.LaunchJobStore(root=s.root).get(job.id)
            seen["status"] = mid.status
            seen["code"] = mid.signin.code if mid.signin else None

        eng = FakeEngine(
            handle=FakeHandle(
                url="https://x/verify",
                code="BQTZ-XKFD",
                ports=[54123],
                signed=True,
                on_wait=on_wait,
            )
        )
        out = lj.run_launch(job, s, eng)
        assert seen["status"] == lj.AWAITING_SIGNIN
        assert seen["code"] == "BQTZ-XKFD"
        assert out.status == lj.DONE
        assert out.signin_detected is True
        assert out.signin is None  # cleared after sign-in resolves
        assert out.step(lj.STEP_SIGNIN).state == lj.STEP_DONE
        assert eng.handle.closed is True

    def test_device_code_not_detected_still_registers(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(handle=FakeHandle(url="https://x/verify", code="AAAA", signed=False))
        out = lj.run_launch(job, s, eng)
        # Not signed in is not fatal — the box still registers so the user can
        # finish sign-in from the dashboard.
        assert out.status == lj.DONE
        assert out.signin_detected is False
        assert out.step(lj.STEP_SIGNIN).state == lj.STEP_SKIPPED
        assert out.step(lj.STEP_CONNECT).state == lj.STEP_DONE
        assert ("register", "i-0abc123456789def0", out.tag) in eng.calls

    def test_provision_failure_marks_failed(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(provision_exc=RuntimeError("AccessDenied: ec2:RunInstances"))
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.FAILED
        assert "AccessDenied" in out.error
        assert out.step(lj.STEP_PREFLIGHT).state == lj.STEP_DONE
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_FAILED
        assert out.step(lj.STEP_SIGNIN).state == lj.STEP_PENDING
        assert "begin_signin" not in [c[0] for c in eng.calls]
        # A provision failure can leave a running, billing stack — it must be rolled
        # back (best-effort) so a transient post-deploy error can't orphan it.
        assert ("teardown", out.tag) in eng.calls
        assert "was removed" in out.error
        # An engine that cannot say whether its stack existed keeps the guard.
        assert s.get(out.id).to_dict().get("never_created") is False

    @pytest.mark.parametrize(
        ("exists", "confirms", "says", "never_says", "never_created"),
        [
            (False, True, "was never created, so it is not billing", "was removed", True),
            (True, True, "was removed so it stops billing", "never created", False),
            (False, False, "did NOT confirm", "not billing", False),
            (
                RuntimeError("Throttling"),
                True,
                "was removed so it stops billing",
                "never created",
                False,
            ),
            (
                False,
                RuntimeError("AccessDenied: cloudformation:DeleteStack"),
                "could not be removed automatically",
                "not billing",
                False,
            ),
        ],
    )
    def test_a_failed_provision_says_whether_a_stack_existed(
        self, tmp_path, exists, confirms, says, never_says, never_created
    ):
        """A refusal before CloudFormation (a denied CreateChangeSet, a subnet with no
        egress) created no stack, so the card must not report one removed. The delete
        runs whatever the lookup said, so an unconfirmed or failed one keeps its billing
        warning.
        Only a confirmed delete of an absent stack is saved as ``never_created``, the
        field the dashboard reads to offer Launch as the retry."""

        class ProbingEngine(FakeEngine):
            def resource_exists(self, *, tag, profile, region):
                self.calls.append(("resource_exists", tag))
                if isinstance(exists, Exception):
                    raise exists
                return exists

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = ProbingEngine(
            provision_exc=RuntimeError("AccessDenied: cloudformation:CreateChangeSet"),
            teardown_confirms=confirms,
            teardown_exc=confirms if isinstance(confirms, Exception) else None,
        )
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.FAILED
        assert [c[0] for c in eng.calls if c[0] in ("resource_exists", "teardown")] == [
            "resource_exists",
            "teardown",
        ]
        assert says in out.error
        assert never_says not in out.error
        # Read through to_dict(), the shape the dashboard receives.
        assert s.get(out.id).to_dict().get("never_created") is never_created

    def test_a_tag_in_use_is_not_rolled_back_or_kept(self, tmp_path):
        from kiro_crew.cloud import ec2

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        in_use = ec2._created_nothing(ec2.TagInUse("kc-1"))
        setattr(in_use, "tag_unverified", True)  # as RealLaunchEngine.provision marks it
        eng = FakeEngine(provision_exc=in_use)
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.FAILED and out.created_nothing is True
        assert out.tag == "" and s.get(out.id).tag == ""
        assert [c for c in eng.calls if c[0] == "teardown"] == []

    def test_a_tag_in_use_found_after_a_cancel_is_not_rolled_back(self, tmp_path):
        import threading

        from kiro_crew.cloud import ec2

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()

        class _CancelledDuringLookup(FakeEngine):
            def provision(self, *, tag, size_key, profile, region):
                cancel.set()
                in_use = ec2._created_nothing(ec2.TagInUse(tag))
                setattr(in_use, "tag_unverified", True)  # as RealLaunchEngine.provision marks it
                raise in_use

        eng = _CancelledDuringLookup()
        out = lj.run_launch(job, s, eng, cancel=cancel)

        assert out.status == lj.CANCELLED and out.tag == "" and s.get(out.id).tag == ""
        assert out.created_nothing is True
        assert [c for c in eng.calls if c[0] == "teardown"] == []

    def test_an_unverified_tag_from_a_failed_lookup_is_not_rolled_back(self, tmp_path):
        from kiro_crew.cloud import aws, ec2

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        exc = aws.AWSError("Rate exceeded", action="cloudformation:DescribeStacks")
        setattr(exc, "tag_unverified", True)
        eng = FakeEngine(provision_exc=ec2._created_nothing(exc))
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.FAILED and out.created_nothing is True and out.tag == ""
        assert [c for c in eng.calls if c[0] == "teardown"] == []

    def test_a_cancel_keeps_the_proof_that_nothing_was_created(self, tmp_path):
        import threading

        from kiro_crew.cloud import aws, ec2

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()

        class _DeniedDuringCancel(FakeEngine):
            def provision(self, *, tag, size_key, profile, region):
                cancel.set()
                raise ec2._created_nothing(aws.AWSError("AccessDenied", action="x:Y"))

        out = lj.run_launch(job, s, _DeniedDuringCancel(), cancel=cancel)
        assert out.status == lj.CANCELLED and out.created_nothing is True
        assert s.get(out.id).created_nothing is True

    def test_the_ec2_engine_answers_existence_from_the_stack_lookup(self, monkeypatch):
        from kiro_crew.cloud import launch_engine as le

        stacks = {"kc-1": {"StackStatus": "ROLLBACK_COMPLETE"}}
        monkeypatch.setattr(le.ec2, "find_stack", lambda tag, profile, region: stacks.get(tag))
        eng = le.RealLaunchEngine()

        assert eng.resource_exists(tag="kc-1", profile="", region="us-east-1") is True
        assert eng.resource_exists(tag="kc-2", profile="", region="us-east-1") is False

    def test_a_failure_after_provisioning_does_not_tear_down_the_crew(self, tmp_path):
        # Once provisioning succeeded the crew exists; a later-step failure (register)
        # must NOT delete it — register even names it so the user can recover it. Only
        # a STEP_PROVISION failure rolls back.
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(
            handle=FakeHandle(already=True),
            register_exc=RuntimeError("could not add to your crews (billing)"),
        )
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.FAILED
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_DONE
        assert not any(c[0] == "teardown" for c in eng.calls)

    def test_registration_unavailable_never_persists_a_reapable_intermediate(self, tmp_path):
        """No save may leave a failed connect step beside a non-terminal status.

        ``reap_orphans`` reads that pair as an interrupted launch and marks it FAILED,
        so a restart then would show a red card over a running crew. Every save is watched.
        """
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")

        seen: list[tuple[str, str]] = []
        real_save = s.save

        def _watched_save(j):
            real_save(j)
            # Read it BACK, so this asserts what a restart would find, not what the
            # in-memory object happens to hold.
            reloaded = lj.LaunchJobStore(root=s.root).get(j.id)
            assert reloaded is not None
            seen.append((reloaded.status, reloaded.step(lj.STEP_CONNECT).state))

        s.save = _watched_save  # type: ignore[method-assign]
        eng = FakeEngine(
            handle=FakeHandle(already=True),
            register_exc=lj.RegistrationUnavailable("registry write raised"),
        )
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.DONE
        assert out.step(lj.STEP_CONNECT).state == lj.STEP_FAILED
        trap = [
            (status, step)
            for status, step in seen
            if step == lj.STEP_FAILED and status not in (lj.DONE, lj.FAILED)
        ]
        assert trap == [], f"a restart here would be reaped to FAILED: {trap}"
        # And the end state a restart would find IS terminal, carrying both facts.
        assert seen[-1] == (lj.DONE, lj.STEP_FAILED)

    def test_a_reaped_restart_after_the_terminal_save_keeps_the_launch_done(self, tmp_path):
        """The consequence side of the same invariant, through the reaper itself.

        Once the single save has landed, the job is terminal, so ``reap_orphans``
        skips it and the DONE with its registration reason survives the restart.
        """
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(
            handle=FakeHandle(already=True),
            register_exc=lj.RegistrationUnavailable("registry write raised"),
        )
        lj.run_launch(job, s, eng)

        # A fresh process: new store over the same root, then the reap it runs once.
        restarted = lj.LaunchJobStore(root=s.root)
        restarted.reap_orphans()

        after = restarted.get(job.id)
        assert after is not None
        assert after.status == lj.DONE
        assert after.step(lj.STEP_CONNECT).state == lj.STEP_FAILED
        assert "registry write raised" in after.error

    def test_registration_unavailable_keeps_the_launch_done_and_says_why(self, tmp_path):
        """The Fargate lane's case: the task launched, only the row is missing.

        DONE is what reports the task as launched, which is the thing that actually
        happened and the thing its owner is paying for. The reason is on the connect
        step AND on the job, because a red card over a running crew would leave them
        with nothing to act on while the crew keeps billing.
        """
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(
            handle=FakeHandle(already=True),
            register_exc=lj.RegistrationUnavailable(
                "The crew is running (task arn:aws:ecs:...:task/crews/abc) but could not be "
                "added to your crews: the task was still PROVISIONING after 180s"
            ),
        )
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.DONE
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_DONE
        assert out.step(lj.STEP_CONNECT).state == lj.STEP_FAILED
        assert "could not be added to your crews" in out.step(lj.STEP_CONNECT).detail
        assert "PROVISIONING" in out.error
        # The crew exists: a launch that got this far is never rolled back.
        assert not any(c[0] == "teardown" for c in eng.calls)

    def test_a_registration_failure_never_claims_the_crew_was_added(self, tmp_path):
        """The connect step's detail is the sentence under the card's icon. Leaving
        the success wording on a failed registration would tell the user to look for
        a crew that is not in the list."""
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine(
            handle=FakeHandle(already=True),
            register_exc=lj.RegistrationUnavailable(
                "could not read the task to register it: AccessDeniedException"
            ),
        )
        out = lj.run_launch(job, s, eng)
        assert "Added to My Crews" not in out.step(lj.STEP_CONNECT).detail

    def test_a_refused_signin_still_outranks_a_registration_failure(self, tmp_path):
        """Two things went wrong and only one is reported as the job's status. The
        sign-in refusal wins: it means the crew serves chats under an identity the
        launch did not ask for, which is worse than being absent from a list.
        """
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        handle = FakeHandle(already=True)
        handle.error = "this box holds a session for a different identity"
        eng = FakeEngine(
            handle=handle,
            register_exc=lj.RegistrationUnavailable(
                "could not read the task to register it: AccessDeniedException"
            ),
        )
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.FAILED
        assert "different identity" in out.error
        assert out.step(lj.STEP_CONNECT).state == lj.STEP_FAILED

    def test_a_rollback_denial_is_kept_whole_in_the_details(self, tmp_path):
        from kiro_crew.cloud import aws

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        whole = "DeleteStack denied: " + "reason word " * 60 + "END"
        denied = aws.AWSError(whole[:400], action="cloudformation:DeleteStack", detail=whole)
        eng = FakeEngine(provision_exc=RuntimeError("boom"), teardown_exc=denied)
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.FAILED and out.error_detail.endswith("END")

    def test_a_provision_error_without_a_summary_is_kept_whole(self, tmp_path):
        from kiro_crew.cloud import aws, ec2

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        whole = "describe-stacks failed: " + "reason word " * 60 + "END"
        err = ec2._created_nothing(aws.AWSError(whole[:300], stderr=whole))
        out = lj.run_launch(job, s, FakeEngine(provision_exc=err))

        assert out.status == lj.FAILED and out.error_detail.endswith("END")

    def test_a_long_registration_error_is_kept_whole_in_the_details(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        reason = "could not read the task to register it: " + "AccessDenied word " * 40 + "END"
        eng = FakeEngine(register_exc=lj.RegistrationUnavailable(reason))
        out = lj.run_launch(job, s, eng)

        assert out.status == lj.DONE and len(out.error) <= 400 and "END" not in out.error
        assert out.error_detail.endswith("END") and s.get(out.id).error_detail == out.error_detail

    def test_a_cancel_during_the_registration_wait_is_not_dropped(self, tmp_path):
        """The register step can block for minutes now, so a cancel can land inside it.

        The Fargate engine polls DescribeTasks for up to three minutes waiting for a
        runtime id, and the cancel route only sets the event -- it tears nothing down.
        Without a check after the step the launch falls straight through to DONE and
        the cancelled crew keeps billing with its cancel silently dropped.
        """
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()

        class _CancelDuringRegister(FakeEngine):
            def register(self, *, instance_id, tag, profile, region):
                # Stands in for the user pressing Cancel while the poll is waiting.
                cancel.set()
                super().register(instance_id=instance_id, tag=tag, profile=profile, region=region)

        eng = _CancelDuringRegister(handle=FakeHandle(already=True))
        out = lj.run_launch(job, s, eng, cancel=cancel)

        assert out.status == lj.CANCELLED
        # The whole point: the compute that was created does not survive the cancel.
        assert any(c[0] == "teardown" for c in eng.calls), eng.calls
        # And the state a restart would read is the cancelled one, not a DONE.
        reloaded = lj.LaunchJobStore(root=s.root).get(job.id)
        assert reloaded is not None
        assert reloaded.status == lj.CANCELLED

    def test_cancel_before_provision(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()
        cancel.set()  # cancelled before it even starts
        out = lj.run_launch(job, s, FakeEngine(), cancel=cancel)
        assert out.status == lj.CANCELLED
        assert out.instance_id == ""

    def test_cancel_during_signin_wait(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")

        def cancel_mid(cancel: threading.Event):
            cancel.set()  # the user cancels while we wait for the code approval

        eng = FakeEngine(
            handle=FakeHandle(url="https://x/verify", code="AAAA", signed=False, on_wait=cancel_mid)
        )
        out = lj.run_launch(job, s, eng, cancel=threading.Event())
        assert out.status == lj.CANCELLED
        assert out.signin is None
        # register must NOT have run after a cancel.
        assert "register" not in [c[0] for c in eng.calls]

    def test_run_launch_on_terminal_job_is_noop(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.DONE
        eng = FakeEngine()
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.DONE
        assert eng.calls == []


@pytest.mark.skipif(
    not platform_compat.IS_POSIX,
    reason="POSIX mode bits are not enforced on Windows (a file reads 0o666, a dir 0o777), "
    "and the cloud routes are POSIX-only anyway — handlers_cloud._guard rejects win32.",
)
class TestFilePermissions:
    def test_a_parked_job_is_not_readable_by_other_local_users(self, tmp_path):
        """A job parked at the sign-in step holds the device code until the human
        approves it. Under umask 022 the file would be 0644 and any other local
        account could read the code and redeem the login."""
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.signin = lj.SigninPrompt(url="https://device.sso/x", code="WXYZ-1234", ports=[])
        s.save(job)

        mode = (s.root / f"{job.id}.json").stat().st_mode & 0o777
        assert mode == 0o600, f"job file is {oct(mode)}, expected 0o600"
        assert s.root.stat().st_mode & 0o777 == 0o700

    def test_a_pre_existing_wide_open_store_dir_is_tightened(self, tmp_path):
        s = _store(tmp_path)
        s.root.mkdir(parents=True)
        s.root.chmod(0o755)  # a legacy install's mode
        s.save(s.create(profile="dev", region="us-east-1", size_key="balanced"))
        assert s.root.stat().st_mode & 0o777 == 0o700

    def test_default_store_root_is_on_the_sensitive_path_floor(self):
        """A job awaiting sign-in persists the device-login URL + code — a credential.
        The default store must live under the ``run/`` tree, which is on the shared
        sensitive-path floor, so agent file tools cannot read (and exfiltrate) it.
        (Same-UID file perms alone don't help: agent tools run as the same user.)"""
        from kiro_crew import security

        store = lj.LaunchJobStore()  # default root; constructing it touches no disk
        assert store.root.parent.name == "run"
        assert store.root.name == "cloud-launch-jobs"
        assert security.is_sensitive_path(str(store.root)) is True
        assert security.is_sensitive_path(str(store.root / "deadbeef1234.json")) is True


class TestRealSigninHandleFailures:
    """A sign-in that cannot be confirmed must not fail the job: run_launch would
    return before STEP_CONNECT, leaving a provisioned, billing instance that was
    never registered and so never appears in the crew list."""

    def _handle(self, monkeypatch, resume_exc=None):
        from kiro_crew.cloud import launch_engine as le

        monkeypatch.setattr(
            le.login,
            "start_device_login",
            lambda *a, **k: SimpleNamespace(
                already_logged_in=False, url="u", code="c", ports=[], close=lambda: None
            ),
        )

        def _resume(*a, **k):
            if resume_exc:
                raise resume_exc

        monkeypatch.setattr(le.login, "resume_login_daemon", _resume)
        monkeypatch.setattr(le.login, "wait_until_logged_in", lambda *a, **k: False)
        return le._RealSigninHandle("i-0abc", "", "us-east-1")

    def test_an_aws_failure_resuming_login_is_unconfirmed_not_fatal(self, monkeypatch):
        from kiro_crew.cloud.aws import AWSError

        h = self._handle(monkeypatch, resume_exc=AWSError("ssm hiccup"))
        assert h.wait(threading.Event()) is False

    def test_a_non_aws_failure_is_also_survivable(self, monkeypatch):
        # These helpers shell out, so an exec/sandbox failure arrives as an
        # unrelated exception type — it must not strand the crew either.
        h = self._handle(monkeypatch, resume_exc=RuntimeError("no sandbox backend"))
        assert h.wait(threading.Event()) is False

    def test_the_wait_stops_at_the_wall_clock_budget(self, monkeypatch):
        from kiro_crew.cloud import launch_engine as le

        h = self._handle(monkeypatch)
        clock = [0.0]
        calls: list[float] = []

        def slow_attempt(*_a, **_k):
            calls.append(clock[0])
            clock[0] += 13.0  # a remote check plus its pause
            return False

        monkeypatch.setattr(le.login, "_now", lambda: clock[0])
        monkeypatch.setattr(le.login, "wait_until_logged_in", slow_attempt)
        assert h.wait(threading.Event()) is False
        assert len(calls) == 12  # 12 × 13 s reaches 150 s, well short of 30 attempts

    def test_a_failure_starting_device_login_does_not_strand_the_crew(self, monkeypatch):
        # start_device_login shells out to SSM. If it raises in the constructor, the
        # job would fail BEFORE register() — stranding a provisioned, billing
        # instance outside the crew list. The handle must instead come back empty and
        # unconfirmed so the launch still registers the crew.
        from kiro_crew.cloud import launch_engine as le

        def _boom(*a, **k):
            raise RuntimeError("transient ssm send-command failure")

        monkeypatch.setattr(le.login, "start_device_login", _boom)
        h = le._RealSigninHandle("i-0abc", "", "us-east-1")  # must NOT raise
        assert h.already_logged_in is False
        assert h.url == ""
        assert h.code == ""
        assert h.ports == []
        h.close()  # tolerates the absent prompt


class TestRealEngineGatewayPort:
    """A provisioned crew takes the stock port on BOTH ends.

    The hub picks its local forward port on its own, so crews share the stock remote
    port: the stack binds its DashboardPort default and the registry records the same.
    """

    def _engine(self, monkeypatch):
        from kiro_crew.cloud import launch_engine as le

        seen = {}
        monkeypatch.setattr(
            le.ec2,
            "deploy",
            lambda **kw: (seen.update(kw) or SimpleNamespace(instance_id="i-0abc")),
        )
        monkeypatch.setattr(le.sizes, "get_tier", lambda k: SimpleNamespace(key=k))
        monkeypatch.setattr(
            le.connect_mod,
            "register_instance",
            lambda iid, **kw: seen.update({"reg": kw}) or "inst-1",
        )
        return le, seen

    def test_provision_and_register_leave_both_ports_at_their_defaults(self, monkeypatch):
        le, seen = self._engine(monkeypatch)
        eng = le.RealLaunchEngine()

        eng.provision(tag="kc-1", size_key="balanced", profile="", region="us-east-1")
        eng.register(instance_id="i-0abc", tag="kc-1", profile="", region="us-east-1")

        # Neither end may pass an override: the stack's DashboardPort default
        # and register_instance's remote_port default name the SAME port (the
        # stock dashboard port), which is what lets one crew reach the other.
        assert "dashboard_port" not in seen
        assert "remote_port" not in seen["reg"]

    def test_the_template_default_and_the_registry_default_name_the_same_port(self):
        """The invariant behind the no-override contract above.

        The template's ``DashboardPort`` Default and ``register_instance``'s signature
        default resolve independently; this is the one place they are compared.
        """
        import re

        from kiro_crew.cloud import ec2
        from kiro_crew.cloud.connect import DEFAULT_REMOTE_DASHBOARD_PORT

        text = ec2.load_template()
        # The template carries CloudFormation short-form tags (!Sub), which a
        # plain YAML load rejects, so read the parameter block textually. The
        # match is anchored to the DashboardPort block's own indentation and
        # guarded below so a template reshape fails loudly instead of matching
        # some other parameter's Default.
        m = re.search(
            r"^  DashboardPort:\n(?:    \S.*\n)*?    Default: (\d+)\n",
            text,
            re.MULTILINE,
        )
        assert m, "DashboardPort parameter with a Default not found in the template"
        assert int(m.group(1)) == DEFAULT_REMOTE_DASHBOARD_PORT


class TestRealEnginePreflight:
    """The credentials gate that runs immediately before `provision`.

    `iam.reachability_check` reports failure in-band rather than raising, so a
    preflight that only inspected `reachable` truthily — or that let an
    unreachable account through — would surface as a confusing mid-provision
    CloudFormation error instead of "your AWS credentials did not resolve".
    """

    def _engine(self, monkeypatch, reach):
        from kiro_crew.cloud import launch_engine as le

        monkeypatch.setattr(le.iam, "reachability_check", lambda profile, region: reach)
        return le.RealLaunchEngine()

    def test_a_reachable_account_passes(self, monkeypatch):
        engine = self._engine(monkeypatch, {"reachable": True})
        assert engine.preflight("default", "us-east-1") is None

    def test_an_unreachable_account_raises_with_the_reported_detail(self, monkeypatch):
        from kiro_crew.cloud.aws import AWSError

        engine = self._engine(
            monkeypatch, {"reachable": False, "detail": "ExpiredToken: session expired"}
        )
        with pytest.raises(AWSError, match="ExpiredToken: session expired"):
            engine.preflight("default", "us-east-1")

    def test_it_falls_back_to_note_then_to_a_generic_reason(self, monkeypatch):
        """`detail` is not guaranteed: the probe reports some failures as `note`,
        and a bare `{"reachable": False}` must still name a cause."""
        from kiro_crew.cloud.aws import AWSError

        engine = self._engine(monkeypatch, {"reachable": False, "note": "no such profile"})
        with pytest.raises(AWSError, match="no such profile"):
            engine.preflight("default", "us-east-1")

        engine = self._engine(monkeypatch, {"reachable": False})
        with pytest.raises(AWSError, match="AWS credentials did not resolve"):
            engine.preflight("default", "us-east-1")

    def test_a_named_cause_leads_the_launch_failure_not_the_cli_text(self, monkeypatch):
        from kiro_crew.cloud.aws import AWSError

        reach = {
            "reachable": False,
            "cause": "region_rejects_credentials",
            "note": "Region af-south-1 rejected these credentials.",
            "detail": "aws: [ERROR]: InvalidClientTokenId",
        }
        engine = self._engine(monkeypatch, reach)
        with pytest.raises(AWSError, match="Region af-south-1 rejected these credentials"):
            engine.preflight("default", "af-south-1")


class TestRealEngineRegistration:
    """`connect.register_instance` is best-effort by contract — it returns None on a
    registry failure instead of raising. The engine must not treat that as success."""

    def test_a_registry_failure_is_not_reported_as_a_finished_launch(self, monkeypatch):
        from kiro_crew.cloud import launch_engine as le

        monkeypatch.setattr(le.connect_mod, "register_instance", lambda *a, **k: None)

        with pytest.raises(RuntimeError) as err:
            le.RealLaunchEngine().register(
                instance_id="i-0abc", tag="kc-3f9a", profile="", region="us-east-1"
            )

        # The instance exists and is billing, so the message must name it.
        assert "i-0abc" in str(err.value)
        assert "kc-3f9a" in str(err.value)
        assert "billing" in str(err.value)

    def test_a_successful_registration_returns_quietly(self, monkeypatch):
        from kiro_crew.cloud import launch_engine as le

        registry: dict = {}

        def _register(instance_id, **kwargs):
            registry[instance_id] = kwargs
            return "inst-7"

        monkeypatch.setattr(le.connect_mod, "register_instance", _register)

        le.RealLaunchEngine().register(
            instance_id="i-0abc", tag="kc-3f9a", profile="", region="us-east-1"
        )
        assert registry == {
            "i-0abc": {"name": "Kiro Crew Cloud (kc-3f9a)", "profile": "", "region": "us-east-1"}
        }


class TestCancelRollsBackTheStack:
    """Cancellation is only observed between steps and the crew is registered last, so
    a cancel after provisioning must delete the stack — otherwise a billing instance
    survives that the dashboard never lists."""

    def _cancel_at_signin(self, tmp_path, **engine_kw):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()

        def _on_wait(ev):
            cancel.set()  # the human gives up while the device code is pending

        eng = FakeEngine(handle=FakeHandle(url="u", code="c", on_wait=_on_wait), **engine_kw)
        out = lj.run_launch(job, s, eng, cancel=cancel)
        return out, eng

    def test_a_cancel_after_provisioning_deletes_the_stack(self, tmp_path):
        out, eng = self._cancel_at_signin(tmp_path)

        assert out.status == lj.CANCELLED
        assert ("teardown", out.tag) in eng.calls
        assert out.step(lj.STEP_PROVISION).detail == f"Removed {out.tag} after cancellation."
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_DONE

    def test_the_saved_job_says_the_removal_is_running_until_it_confirms(self, tmp_path):
        """The job is saved ``cancelled`` before the minutes-long delete. A reader of
        that file must see the removal step still running, or the dashboard stops
        polling and never learns whether the instance stopped billing."""
        entered, release = threading.Event(), threading.Event()

        class BlockingTeardown(FakeEngine):
            def teardown(self, *, tag, profile, region):
                entered.set()
                assert release.wait(10), "the test never released the teardown"
                return True

        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()
        eng = BlockingTeardown(
            handle=FakeHandle(url="u", code="c", on_wait=lambda ev: cancel.set())
        )
        worker = threading.Thread(
            target=lj.run_launch, args=(job, s, eng), kwargs={"cancel": cancel}
        )
        worker.start()
        try:
            assert entered.wait(10), "the rollback never reached the teardown"
            during = _store(tmp_path).get(job.id)
            assert during.status == lj.CANCELLED
            assert during.step(lj.STEP_PROVISION).state == lj.STEP_ACTIVE
            assert during.step(lj.STEP_PROVISION).detail == f"Removing {job.tag}…"
        finally:
            release.set()
            worker.join(10)
        assert not worker.is_alive()

        after = _store(tmp_path).get(job.id)
        assert after.status == lj.CANCELLED
        assert after.step(lj.STEP_PROVISION).state == lj.STEP_DONE
        assert after.step(lj.STEP_PROVISION).detail == f"Removed {job.tag} after cancellation."

    def test_an_unconfirmed_delete_is_not_reported_as_removed(self, tmp_path):
        """`destroy(wait=False)` only means the request was accepted. A stack that
        later reaches DELETE_FAILED must not leave the job claiming "Removed" — the
        user would believe billing stopped while the instance is still up."""
        out, _ = self._cancel_at_signin(tmp_path, teardown_confirms=False)

        assert out.status == lj.CANCELLED
        detail = out.step(lj.STEP_PROVISION).detail or ""
        assert "Removed" not in detail
        assert out.tag in (out.error or "")
        assert "did NOT confirm" in (out.error or "")
        assert "billing" in (out.error or "")
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_FAILED

    def test_a_failed_rollback_names_the_stack_so_the_user_can_remove_it(self, tmp_path):
        out, _ = self._cancel_at_signin(tmp_path, teardown_exc=RuntimeError("access denied"))

        assert out.status == lj.CANCELLED
        assert out.tag in (out.error or ""), "the user must be told what to delete"
        assert "billing" in (out.error or "")
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_FAILED

    def test_a_provision_that_fails_after_a_cancel_is_a_cancel(self, tmp_path):
        """The engine may retry a refused launch in another zone; it is handed the
        cancel, and its failure once the owner cancelled rolls back as a cancel."""
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()
        seen: list = []

        class RetryingEngine(FakeEngine):
            def provision(self, *, tag, size_key, profile, region, cancelled):
                seen.append(cancelled)
                cancel.set()  # the owner cancels while the deploy runs
                raise RuntimeError("no capacity in any zone")

        eng = RetryingEngine()
        out = lj.run_launch(job, s, eng, cancel=cancel)

        assert seen == [cancel.is_set]
        assert out.status == lj.CANCELLED
        assert ("teardown", out.tag) in eng.calls

    def test_a_cancel_before_provisioning_deletes_nothing(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        cancel = threading.Event()
        cancel.set()  # cancelled before the first step runs

        eng = FakeEngine()
        out = lj.run_launch(job, s, eng, cancel=cancel)

        assert out.status == lj.CANCELLED
        assert not any(c[0] == "teardown" for c in eng.calls)
        assert not any(c[0] == "provision" for c in eng.calls)


class TestSigninPromptRetention:
    def test_an_unsigned_wait_keeps_the_code_the_message_tells_you_to_use(self, tmp_path):
        """When the wait runs out the step says "finish it from the dashboard" — which
        is only possible if the dashboard still has the URL and code. Clearing the
        prompt here is what made that instruction a dead end."""
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")

        class UnsignedEngine(FakeEngine):
            def begin_signin(self, *, instance_id, profile, region):
                return FakeHandle(url="https://device.sso/verify", code="WXYZ-1234", signed=False)

        out = lj.run_launch(job, s, UnsignedEngine())

        assert out.signin_detected is False
        assert out.signin is not None, "the device code must survive an unsigned wait"
        assert out.signin.code == "WXYZ-1234"
        assert out.step(lj.STEP_SIGNIN).state == lj.STEP_SKIPPED


class TestOrphanReaping:
    def test_a_freshly_created_job_survives_a_concurrent_reap(self, tmp_path):
        """The reap runs off the event loop, so it can list the job dir between
        create() and the worker's adopt(). If it terminalized the new job, the
        "already running" guard would stop seeing it and the user's retry would
        provision — and bill for — a second stack."""
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")

        reaped = s.reap_orphans()  # as if a concurrent request triggered it now

        assert job.id not in reaped
        assert s.get(job.id).status != lj.FAILED

    """A launch runs on a daemon thread, so a restart kills the worker while the
    file still says ``running``. A fresh store must not leave that job pending
    forever — the UI would poll a card that can never advance."""

    def test_a_job_left_running_by_a_dead_gateway_is_terminalized(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.RUNNING
        job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
        job.tag_unchecked = False  # past its tag check, so its create may have run
        s.save(job)

        # A NEW store models the next gateway process: it owns nothing.
        reaped = _store(tmp_path).reap_orphans()

        assert reaped == [job.id]
        after = _store(tmp_path).get(job.id)
        assert after is not None
        assert after.status == lj.FAILED
        assert after.terminal
        assert "restarted" in (after.error or "")
        # the step that was mid-flight must not still read as active
        assert after.step(lj.STEP_PROVISION).state == lj.STEP_FAILED

    def test_a_job_this_process_owns_is_left_alone(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.RUNNING
        s.save(job)
        s.adopt(job.id)  # a worker here is driving it

        assert s.reap_orphans() == []
        still = s.get(job.id)
        assert still is not None and still.status == lj.RUNNING

    def _cancelled_mid_removal(self, tmp_path, *, error=""):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.CANCELLED
        job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
        job.tag_unchecked = False  # a rollback runs only for a tag checked as this job's
        job.step(lj.STEP_PROVISION).detail = f"Removing {job.tag}…"
        job.error = error
        s.save(job)
        return s, job

    def test_a_removal_cut_short_by_a_restart_is_failed_not_left_spinning(self, tmp_path):
        """A cancelled job whose removal step is still active lost its rollback with
        the old process. Left alone, the dashboard would poll a spinner forever and
        never say the instance may still be billing."""
        _, job = self._cancelled_mid_removal(tmp_path, error="Earlier note.")

        reaped = _store(tmp_path).reap_orphans()

        assert reaped == [job.id]
        after = _store(tmp_path).get(job.id)
        assert after.status == lj.CANCELLED
        assert after.step(lj.STEP_PROVISION).state == lj.STEP_FAILED
        assert after.error.startswith("Earlier note. Interrupted")
        assert "restarted" in after.error
        assert "billing" in after.error
        assert job.tag in after.error

    def test_a_removal_this_process_is_running_is_left_alone(self, tmp_path):
        s, job = self._cancelled_mid_removal(tmp_path)

        assert s.reap_orphans() == []
        still = s.get(job.id)
        assert still.step(lj.STEP_PROVISION).state == lj.STEP_ACTIVE
        assert still.error == ""

    def test_terminal_jobs_are_untouched(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        job.status = lj.DONE
        s.save(job)
        assert _store(tmp_path).reap_orphans() == []
        after = _store(tmp_path).get(job.id)
        assert after is not None and after.status == lj.DONE


class TestProvisionerOnTheJob:
    """``provider_id`` and per-provisioner step labels on the persisted job."""

    def test_provider_id_defaults_to_the_builtin_and_round_trips(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        assert job.provider_id == "aws_ec2"
        assert job.to_dict()["provider_id"] == "aws_ec2"
        assert lj.LaunchJobStore(root=s.root).get(job.id).provider_id == "aws_ec2"

    def test_pre_seam_job_file_loads_as_the_builtin(self):
        """A job written before the seam has no key; it was an EC2 launch."""
        d = lj.LaunchJob(id="a" * 12, profile="", region="", size_key="balanced").to_dict()
        del d["provider_id"]
        assert lj.LaunchJob.from_dict(d).provider_id == "aws_ec2"
        d["provider_id"] = ""
        assert lj.LaunchJob.from_dict(d).provider_id == "aws_ec2"

    def test_non_builtin_size_key_is_not_checked_against_the_ec2_ladder(self, tmp_path):
        """Another provisioner's ``size_key`` is its own vocabulary; refusing it here
        against ``sizes.py`` would refuse every non-EC2 launch."""
        job = _store(tmp_path).create(
            profile="",
            region="us-west-2",
            size_key="dev.standard1.large",
            provider_id="devspace",
        )
        assert job.provider_id == "devspace"
        assert job.size_key == "dev.standard1.large"

    def test_step_labels_override_only_known_keys(self, tmp_path):
        job = _store(tmp_path).create(
            profile="",
            region="",
            size_key="s",
            provider_id="devspace",
            step_labels={lj.STEP_PROVISION: "Create the DevSpace", "bogus": "ignored"},
        )
        labels = {st.key: st.label for st in job.steps}
        assert labels[lj.STEP_PROVISION] == "Create the DevSpace"
        assert labels[lj.STEP_PREFLIGHT] == "Check your AWS setup"  # untouched core label
        assert [st.key for st in job.steps] == [
            lj.STEP_PREFLIGHT,
            lj.STEP_PROVISION,
            lj.STEP_SIGNIN,
            lj.STEP_CONNECT,
        ]

    def test_default_steps_with_no_overrides_are_the_core_labels(self):
        assert [s.to_dict() for s in lj.default_steps()] == [
            s.to_dict() for s in lj.default_steps({})
        ]
        assert lj.default_steps()[0].label == "Check your AWS setup"

    def test_rollback_wording_names_what_the_provisioner_created(self, tmp_path):
        """Only the built-in creates a CloudFormation stack; telling a DevSpace
        user to look for an "EC2 stack" sends them to the wrong console."""
        s = _store(tmp_path)
        ec2 = s.create(profile="", region="", size_key="balanced")
        lj.run_launch(ec2, s, FakeEngine(provision_exc=RuntimeError("boom")))
        assert "EC2 stack" in ec2.error

        s2 = _store(tmp_path / "two")
        other = s2.create(profile="", region="", size_key="s", provider_id="devspace")
        lj.run_launch(other, s2, FakeEngine(provision_exc=RuntimeError("boom")))
        assert "EC2 stack" not in other.error
        assert "instance" in other.error

    def test_reap_wording_names_what_the_provisioner_created(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="", region="", size_key="s", provider_id="devspace")
        job.status = lj.RUNNING
        s.save(job)
        reaped = lj.LaunchJobStore(root=s.root)
        reaped.reap_orphans()
        got = reaped.get(job.id)
        assert got.status == lj.FAILED
        assert "EC2 stack" not in got.error
        assert "instance may still exist" in got.error


class TestTargetCompatibilityIsDecidedBeforeProvisioning:
    def test_legacy_engine_with_identity_center_target_fails_at_preflight(self, tmp_path):
        """The engine cannot receive a login_target; a job carrying an Identity
        Center target must fail BEFORE `provision` runs. Deciding it at the
        sign-in step would strand a billed, running, unregistered instance that
        no teardown arm covers (those fire only on a provision-step failure)."""
        from kiro_crew.cloud.login_target import KiroLoginTarget

        s = _store(tmp_path)
        job = s.create(
            profile="dev",
            region="us-east-1",
            size_key="balanced",
            login_target=KiroLoginTarget(
                license="pro", start_url="https://example.awsapps.com/start", region="us-east-1"
            ),
        )
        eng = FakeEngine()  # begin_signin(instance_id, profile, region): the legacy shape
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.FAILED
        assert out.step(lj.STEP_PREFLIGHT).state == lj.STEP_FAILED
        assert out.step(lj.STEP_PROVISION).state == lj.STEP_PENDING
        assert "login_target" in out.error and "Builder ID" in out.error
        # Nothing was provisioned, so nothing needed tearing down or registering.
        assert [c[0] for c in eng.calls] == []

    def test_legacy_engine_with_default_target_still_launches(self, tmp_path):
        s = _store(tmp_path)
        job = s.create(profile="dev", region="us-east-1", size_key="balanced")
        eng = FakeEngine()
        out = lj.run_launch(job, s, eng)
        assert out.status == lj.DONE
        assert [c[0] for c in eng.calls] == ["preflight", "provision", "begin_signin", "register"]


class TestTheRegionIsDefaulted:
    """A launch with no region must not reach preflight with an empty one.

    Preflight would report ``region='' is not a region``, which reads as malformed
    rather than absent. A form with no region field posts "", so the default is applied
    here, where every caller passes.
    """

    def test_an_empty_region_takes_the_configured_one(self, tmp_path, monkeypatch):
        monkeypatch.setattr(lj, "_default_region", lambda: "eu-west-2")
        job = _store(tmp_path).create(profile="dev", region="", size_key="balanced")
        assert job.region == "eu-west-2"

    def test_a_named_region_is_never_overridden(self, tmp_path, monkeypatch):
        """The reader's choice wins. A default that replaced a supplied value
        would silently launch in a region nobody picked."""
        monkeypatch.setattr(lj, "_default_region", lambda: "eu-west-2")
        job = _store(tmp_path).create(profile="dev", region="us-east-1", size_key="balanced")
        assert job.region == "us-east-1"

    def test_the_default_reads_the_operators_configured_region(self, monkeypatch):
        """Sourced from the same config the other lanes read, so the two cannot
        disagree about which region the operator chose."""
        import kiro_crew.cloud.config as cloud_config_mod

        monkeypatch.setattr(
            cloud_config_mod.CloudConfig,
            "load",
            staticmethod(lambda: SimpleNamespace(region="ap-southeast-1")),
        )
        assert lj._default_region() == "ap-southeast-1"

    def test_an_unreadable_config_leaves_the_region_empty(self, monkeypatch):
        """A launch must not fail on a bad config file here.

        An empty region means the preflight refusal stands, which is the same
        outcome as before this default existed and names the real problem --
        whereas raising would replace a readable refusal with a traceback.
        """
        import kiro_crew.cloud.config as cloud_config_mod

        def _boom():
            raise OSError("cloud.json is unreadable")

        monkeypatch.setattr(cloud_config_mod.CloudConfig, "load", staticmethod(_boom))
        assert lj._default_region() == ""


def test_a_new_tag_is_long_enough_that_two_gateways_never_draw_the_same_one() -> None:
    """Two launches that share a tag share a stack, so one's rollback deletes the other's host."""
    from kiro_crew.cloud import ec2, fargate_engine, wizard
    from kiro_crew.cloud.fargate import runtask

    tag = lj.new_tag()
    prefix, digits = tag[:3], tag[3:]
    assert prefix == "kc-"
    assert len(digits) >= 16 and set(digits) <= set("0123456789abcdef")
    assert wizard._new_tag is lj.new_tag
    # The names built from the tag stay inside their limits.
    assert ec2.validate_tag(tag) == tag
    assert len(fargate_engine._started_by_for(tag)) <= runtask.STARTED_BY_MAX


def test_a_lightsail_hosts_connect_step_does_not_claim_my_crews() -> None:
    from types import SimpleNamespace

    from kiro_crew.cloud import launch_job as lj_mod
    from kiro_crew.platform.defaults import LIGHTSAIL_PROVISIONER_ID

    assert lj_mod.connect_done_detail(
        SimpleNamespace(provider_id=LIGHTSAIL_PROVISIONER_ID), signed=True
    ) == ("The host answered its check.")
    assert lj_mod.connect_done_detail(SimpleNamespace(provider_id="aws_ec2"), signed=True) == (
        "Added to My Crews."
    )
