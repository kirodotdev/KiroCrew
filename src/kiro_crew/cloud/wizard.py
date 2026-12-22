"""The interactive ``kirocrew cloud launch`` wizard.

One command → answer at most a question or two → KiroCrew running on a
correctly-sized, correctly-configured EC2 box in the user's own AWS account,
backend signed in, browser open on the live dashboard.

The wizard is thin orchestration: it prints the UI (:mod:`cloud.ui`) and calls
into the testable engine modules (:mod:`cloud.ec2`, :mod:`cloud.iam`,
:mod:`cloud.login`, :mod:`cloud.connect`). All AWS work runs through the
``run_aws`` chokepoint.
"""

from __future__ import annotations

import dataclasses
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from kiro_crew.cloud import connect as connect_mod
from kiro_crew.cloud import ec2, ec2_failure, iam, login, sizes, ssm, ui
from kiro_crew.cloud.aws import AWSError, CloudActionDenied
from kiro_crew.cloud.config import DEFAULT_REGION
from kiro_crew.cloud.launch_state import LaunchState
from kiro_crew.cloud.login_target import KiroLoginTarget, LoginTargetError
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.validation import ValidationError

_TOTAL_STEPS = 6

# How often to poll CloudFormation events / the on-box log while launching.
_PROGRESS_POLL_SECS = 8
# A launch quiet for this long prints the elapsed time, so the wait never looks hung.
_HEARTBEAT_SECS = 30
# Indirections so tests can stub the poll sleep and the clocks.
_sleep = time.sleep
_now = time.monotonic
_wall_now = time.time


def _deploy_with_progress(
    *,
    tag: str,
    tier: sizes.SizeTier,
    profile: str,
    region: str,
    subnet_id: str = "",
    disable_rollback: bool = False,
    ami_id: str = "",
    extra_packages: str = "",
    ssm_kms_key_arn: str = "",
) -> ec2.DeployResult:
    """Run ``ec2.deploy`` while streaming live CloudFormation + bootstrap logs.

    ``ec2.deploy`` blocks (the ``aws cloudformation deploy`` call waits on the
    WaitCondition), so we run it in a background thread and, on this thread,
    poll + print: (1) each new stack resource event, and (2) once the instance
    exists, the bootstrap's own phase lines from ``/var/log/kirocrew-setup.log``
    over SSM. This replaces the opaque spinner with real progress and makes
    failures diagnosable.
    """
    box: dict[str, object] = {}
    # Capture the detached `aws cloudformation deploy` child so a Ctrl+C on THIS
    # (main) thread can terminate it — otherwise the deploy runs on a daemon
    # thread whose run_aws KeyboardInterrupt handler never fires (the signal hits
    # the main thread), leaving the child (up to 1800s) orphaned.
    deploy_proc: dict[str, object] = {}

    def _run() -> None:
        try:
            box["result"] = ec2.deploy(
                tag=tag,
                tier=tier,
                profile=profile,
                region=region,
                subnet_id=subnet_id,
                disable_rollback=disable_rollback,
                ami_id=ami_id,
                extra_packages=extra_packages,
                ssm_kms_key_arn=ssm_kms_key_arn,
                proc_sink=lambda p: deploy_proc.__setitem__("proc", p),
                on_network_fallback=ui.info,
                on_main_fallback=ui.warn,
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced on join
            box["error"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()

    seen_events: set[str] = set()
    seen_log_lines: set[str] = set()
    instance_id = ""
    ui.detail("Streaming CloudFormation + bootstrap progress:")
    try:
        _stream_progress(worker, tag, profile, region, seen_events, seen_log_lines, instance_id)
    except BaseException:
        # A Ctrl+C (KeyboardInterrupt) OR any other exception out of the progress
        # poll loop (e.g. a transient AWS error the loop doesn't swallow) would
        # otherwise skip worker.join() and orphan the detached `aws cloudformation
        # deploy` child (~1800s). Terminate that child before propagating, so no
        # failure path leaves it running. Re-raise so handle_cloud renders the
        # abort/error message.
        proc = deploy_proc.get("proc")
        if proc is not None:
            _terminate_deploy(proc)
        raise

    worker.join()
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box["result"]  # type: ignore[return-value]


def _wait_for_creating_stack(tag: str, profile: str, region: str) -> None:
    """Wait for a stack another launch started, printing the same progress as a deploy.

    The wait only polls, so a Ctrl+C here leaves nothing to stop; the caller names the
    stack. The caller reads the stack's outcome afterwards.
    """
    worker = threading.Thread(target=ec2.wait_for_create, args=(tag, profile, region), daemon=True)
    worker.start()
    ui.detail("Streaming CloudFormation + bootstrap progress:")
    _stream_progress(worker, tag, profile, region, set(), set(), "")
    worker.join()


def _terminate_deploy(proc: object) -> None:
    """Best-effort SIGTERM→SIGKILL of an interrupted deploy child."""
    try:
        if proc.poll() is None:  # type: ignore[attr-defined]
            proc.terminate()  # type: ignore[attr-defined]
            proc.wait(timeout=5)  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - best effort on interrupt
        try:
            proc.kill()  # type: ignore[attr-defined]
        except Exception:
            pass


def _event_age(ev: dict[str, str]) -> float:
    """Seconds since *ev* happened; 0 when its time is missing, unreadable or in the future."""
    try:
        at = datetime.fromisoformat(ev.get("timestamp", "").replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return max(0.0, _wall_now() - at.timestamp())


def _stream_progress(
    worker: "threading.Thread",
    tag: str,
    profile: str,
    region: str,
    seen_events: set,
    seen_log_lines: set,
    instance_id: str,
) -> None:
    """Poll + print stack events and on-box bootstrap log until the worker ends."""
    started = last_output = _now()
    # The stack is at its WaitCondition: all that is left is the instance reporting back.
    waiting = announced = warned = False
    waiting_since: Optional[float] = None
    wait_age = 0.0  # how old the wait already was when its event was read (a rerun joins late)
    while worker.is_alive():
        printed = False
        # 1) New stack resource events.
        try:
            for ev in ec2.list_stack_events(tag, profile, region):
                if ev["id"] in seen_events:
                    continue
                seen_events.add(ev["id"])
                if ev["resource"] in ("", tag) and "IN_PROGRESS" in ev["status"]:
                    continue
                marker = "FAILED" in ev["status"]
                line = f"  {ev['status']:<22} {ev['resource']}"
                (ui.fail if marker else ui.detail)(line.rstrip())
                printed = True
                if ev["reason"] and (marker or "COMPLETE" not in ev["status"]):
                    ui.detail(f"      {ev['reason'][:200]}")
                # The event's physical id IS the instance id; the stack's
                # InstanceId output only exists once the WaitCondition completes.
                if ev["resource"] == "Instance" and ev["physical_id"]:
                    instance_id = ev["physical_id"]
                if ev["resource"] == "WaitCondition":
                    waiting = ev["status"] == "CREATE_IN_PROGRESS"
                    if waiting and not announced:
                        announced = True
                        wait_age = _event_age(ev)
                        ui.detail(
                            "      Waiting for the instance to install Kiro Crew and report back: "
                            f"usually about {ec2_failure.SETUP_USUAL_SECS // 60} minutes. AWS gives "
                            f"up {ec2_failure.SETUP_WAIT_SECS // 60} minutes after this step starts."
                        )
        except AWSError:
            pass
        # 2) On-box bootstrap phase lines (once the instance is up + SSM-managed).
        if instance_id:
            for logln in _fetch_bootstrap_log(instance_id, profile, region):
                if logln in seen_log_lines:
                    continue
                if not seen_log_lines:
                    ui.detail(
                        "      (setup phases only; full log:"
                        " /var/log/kirocrew-setup.log on the instance)"
                    )
                seen_log_lines.add(logln)
                ui.detail(f"      [box] {logln.strip()[:180]}")
                printed = True
        now = _now()
        # An unreadable log looks the same, so the text claims only what the stack shows.
        silent = waiting and not seen_log_lines
        if waiting_since is None and waiting:
            waiting_since = now - wait_age
        waited = now - waiting_since if waiting_since is not None else 0.0
        if silent and not warned and waited >= ec2_failure.SETUP_USUAL_SECS:
            warned = printed = True
            ui.warn(
                "AWS still has no completion signal from the instance after "
                f"{ec2_failure.SETUP_USUAL_SECS // 60} minutes, longer than a setup usually "
                "takes, and no setup step could be read from it."
            )
            for line in setup_report(instance_id, profile, region) if instance_id else []:
                ui.detail(f"  {line}")
            ui.detail("  Still waiting; press Ctrl+C to stop waiting.")
        if printed:
            last_output = now
        elif now - last_output >= _HEARTBEAT_SECS:
            mins, secs = divmod(int(now - started), 60)
            nothing = "; no completion signal from the instance yet" if silent else ""
            ui.detail(f"  still working… {mins}:{secs:02d} elapsed{nothing}")
            last_output = now
        _sleep(_PROGRESS_POLL_SECS)


# How long to wait for a resumed instance's SSM agent to come back online.
_SSM_READY_TIMEOUT_SECS = 180
_SSM_READY_POLL_SECS = 6


def _ensure_running_and_ssm_ready(instance_id: str, profile: str, region: str) -> bool:
    """Start a stopped resumed instance and wait for SSM to report Online.

    A resumed stack (`launch` after `stop`) may be stopped; every downstream step
    is over SSM, which fails until the box is running AND its SSM agent has
    re-registered. Returns True when SSM is Online (or was already), False on a
    timeout / start failure (caller aborts with a clear message).
    """
    state = ec2._instance_state(instance_id, profile, region)
    if state in ("stopped", "stopping"):
        ui.info(f"Instance is {state}; starting it…")
        try:
            aws_start_instance(instance_id, profile, region)
        except AWSError as exc:
            ui.fail(f"could not start the instance: {exc}")
            return False
    elif state and state != "running":
        # pending / shutting-down / terminated — can't proceed reliably.
        if state == "terminated":
            ui.fail("the saved instance is terminated — run `kirocrew cloud launch --new`.")
            return False
        ui.info(f"Instance is {state}; waiting for it to run…")

    # Wait for SSM to report the node Online (agent up), so login/tunnel work.
    waited = 0
    with ui.Spinner("Waiting for the instance's SSM agent to come online…"):
        while waited < _SSM_READY_TIMEOUT_SECS:
            if ssm.instance_is_managed(instance_id, profile, region):
                ui.ok("Instance is running and SSM is online.")
                return True
            _sleep(_SSM_READY_POLL_SECS)
            waited += _SSM_READY_POLL_SECS
    ui.fail(
        "the instance did not report SSM Online in time. Check "
        "`kirocrew cloud status`; the agent may still be starting — retry shortly."
    )
    return False


def aws_start_instance(instance_id: str, profile: str, region: str) -> None:
    """Start a single instance by id (thin wrapper over the aws chokepoint)."""
    from kiro_crew.cloud import aws as _aws

    _aws.checked(
        ["ec2", "start-instances", "--instance-ids", instance_id],
        profile,
        region,
        action="ec2:StartInstances",
    )


def _verify_operational(
    instance_id: str,
    profile: str,
    region: str,
    *,
    assume_yes: bool = False,
    login_target: Optional[KiroLoginTarget] = None,
    relogin: bool = True,
) -> str:
    """Confirm the box is FULLY operational: kiro-cli signed in AS THE RIGHT IDENTITY so chats work.

    A gateway that serves HTTP still errors on every new chat if the kiro-cli
    backend is logged out (the ACP session exits with 'not logged in'). This
    checks that state and, when logged out, drives one interactive re-login so
    the user finishes with a box where chat actually works — not just a page
    that loads. With an Identity Center *login_target*, a valid session for the
    WRONG identity is reported as a mismatch rather than as success.

    Returns one of ``"ok"`` (signed in as the target), ``"mismatch"`` (a valid
    session for a DIFFERENT identity — only ``cloud logout`` fixes it, so the
    launch must not report success), or ``"unsigned"`` (no session, or the
    check itself failed). The three are distinct because the caller's exit code
    depends on it: a mismatch is a failed launch, an unsigned box is a warning.
    With ``relogin=False`` a signed-out box is reported ``"unsigned"`` without
    starting a new device code.
    """
    target = login_target or KiroLoginTarget()
    ui.info(f"Verifying the Kiro backend is signed in as {target.describe()} (so new chats work)…")
    try:
        if login.is_logged_in(instance_id, profile, region, target=target):
            ui.ok("Kiro backend signed in — new chats will work.")
            return "ok"
        # EVERY target is checked for a wrong-identity session, the Builder ID
        # default included: a reused instance holding an Identity Center session
        # is not "signed in" for a Builder ID launch, and declining the re-login
        # below must not turn that into an exit-0 warning.
        state = login.remote_identity_state(instance_id, profile, region, target=target)
        if state == "mismatch":
            ui.warn(
                f"The instance is signed in to a DIFFERENT Kiro identity than {target.describe()}."
            )
            ui.detail(
                f"Sign the wrong account out and the right one in: {target.recovery_command()}"
            )
            return "mismatch"
    except AWSError as exc:
        # Transient SSM/API failure — we could not *check*, which is not the
        # same as "not signed in". Say so instead of a misleading warning.
        ui.warn("Could not verify sign-in state (transient AWS/SSM error).")
        ui.detail(f"{exc} — check later with: kirocrew cloud login")
        return "unsigned"

    ui.warn("Kiro backend is NOT signed in — a new chat would error.")
    if not relogin:
        return "unsigned"
    if not assume_yes and not ui.confirm("Sign in to Kiro now?", default=True):
        return "unsigned"

    try:
        prompt = login.start_device_login(
            instance_id, profile, region, open_browser=True, target=target
        )
    except AWSError as exc:
        ui.fail(str(exc))
        return "unsigned"
    if prompt.already_logged_in:
        ui.ok("Signed in.")
        return "ok"
    if not prompt.url:
        # A social-login prompt can come back with a LIVE port-forward tunnel
        # (prompt.port_forward) but no URL to show. Returning here without
        # prompt.close() orphans that SSM child + its loopback callback port (the
        # launch() no-url branch already closes it — mirror that). close() is a
        # no-op when there's no tunnel, so it's safe on the device-code path too.
        prompt.close()
        ui.detail(prompt.error or login.social_login_hint(prompt))
        # kiro-cli's "already logged in" over a WRONG identity surfaces here as a
        # verified mismatch with no URL -- a refusal, not the social-login case.
        return "mismatch" if prompt.identity_mismatch else "unsigned"
    if prompt.browser_opened:
        ui.note(f"Opened {ui.CYAN}{prompt.url}{ui.RESET} — approve the code to finish.")
    else:
        ui.note(f"Open {ui.CYAN}{prompt.url}{ui.RESET} and approve the code.")
    if prompt.code:
        ui.detail(f"Verification code: {prompt.code}")
    login.resume_login_daemon(instance_id, profile, region, target=target)
    try:
        with ui.Spinner(
            f"Waiting for sign-in approval (up to {login.signin_wait_limit()})…"
        ) as spinner:
            signed = login.wait_until_logged_in(
                instance_id,
                profile,
                region,
                target=target,
                on_wait=lambda left: spinner.status(login.signin_wait_status(left)),
            )
    finally:
        prompt.close()
    if signed:
        ui.ok("Signed in — new chats will work now.")
    return "ok" if signed else "unsigned"


def _fetch_bootstrap_log(instance_id: str, profile: str, region: str) -> list[str]:
    """Best-effort read of the bootstrap's phase lines over SSM (empty on any error).

    The phase lines are the template's markers and install.sh's ``  [n/m] <step>``
    headers, so the long install phase shows which step it is on.

    Selected on the box from the whole log, so a phase line that scrolled past
    between two polls under build output is still returned; carriage returns
    split first, so one written after a spinner frame still starts a line.
    """
    # `/var/log/kirocrew-setup.log` is a path on the instance, not on this host, so
    # it is spelled in the remote command rather than hoisted into a constant here.
    try:
        res = ssm.run_command(
            instance_id,
            "tr '\\r' '\\n' 2>/dev/null < /var/log/kirocrew-setup.log "
            "| grep -aE '^(=== |--- |BOOTSTRAP FAILED|  \\[[0-9]+/[0-9]+\\] )' || true",
            profile,
            region,
            run_as="root",
            total_wait=30,
        )
    except AWSError:
        return []
    if not res.ok:
        return []
    return [safe_terminal_line(ln) for ln in (res.stdout or "").splitlines() if ln.strip()]


_REPORT_LINES = 10  # how many of the setup's last phase lines a report shows


def setup_report(instance_id: str, profile: str, region: str) -> list[str]:
    """What can be read about an instance whose setup has not finished, in plain words."""
    state = ec2._instance_state(instance_id, profile, region)
    if state not in ("running", "unknown"):
        return [f"Instance {instance_id} is {state or 'gone'}, so its setup log cannot be read."]
    ping = ssm.managed_node_ping_status(instance_id, profile, region)
    if ping is None:
        return [f"Could not read from AWS whether instance {instance_id} is reachable."]
    if ping != "Online":
        return [
            f"Instance {instance_id} is not connected to AWS Systems Manager, so its setup log "
            f"cannot be read. In a setup's first {ec2_failure.SETUP_USUAL_SECS // 60} minutes that "
            f"can be normal; after that, the likeliest cause is {ec2_failure.NO_INTERNET}."
        ]
    try:
        lines = _fetch_bootstrap_log(instance_id, profile, region)
    except CloudActionDenied:
        return [f"The setup log of instance {instance_id} cannot be read from an agent session."]
    if not lines:
        return [
            f"AWS Systems Manager shows instance {instance_id} online, but no setup steps were "
            "returned from its setup log."
        ]
    return [
        f"Setup log of instance {instance_id}, last steps "
        "(full log: /var/log/kirocrew-setup.log on the instance):",
        *(f"  {ln.strip()[:180]}" for ln in lines[-_REPORT_LINES:]),
    ]


def _last_instance_event(tag: str, profile: str, region: str) -> Optional[dict[str, str]]:
    """The newest stack event that names the instance, or None when none was created."""
    events = reversed(ec2.list_stack_events(tag, profile, region))
    return next((e for e in events if e["resource"] == "Instance" and e["physical_id"]), None)


def unfinished_setup_report(tag: str, profile: str, region: str) -> list[str]:
    """:func:`setup_report` for a stack with no ``InstanceId`` output, or ``[]``.

    A stack still creating, or one that failed, has no outputs; its events name the instance.
    """
    ev = _last_instance_event(tag, profile, region)
    if ev is None:
        return []
    # EC2 soon forgets a deleted instance, which would then read as one with no network.
    if ev["status"] == "DELETE_COMPLETE":
        return [f"CloudFormation removed instance {ev['physical_id']}; its log cannot be read."]
    lead = [f"CloudFormation is removing instance {ev['physical_id']}."]
    report = setup_report(ev["physical_id"], profile, region)
    return lead + report if ev["status"] == "DELETE_IN_PROGRESS" else report


@dataclass(frozen=True)
class _ExistingLaunch:
    """A CloudFormation stack that can be resumed by ``cloud launch``."""

    tag: str
    stack_name: str
    stack_status: str = ""
    saved: bool = False


def _credential_source(profile: str) -> str:
    """Name where the aws CLI takes this launch's credentials from.

    Env-var keys are scrubbed from the child env (see ``aws.run_aws``), so the
    source is always a profile: ``--profile``, else ``AWS_PROFILE`` /
    ``AWS_DEFAULT_PROFILE``, else the default profile.
    """
    if profile:
        return f"profile {profile}"
    for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        value = os.environ.get(var, "").strip()
        if value:
            return f"profile {value} from {var}"
    return "the default profile"


def _new_tag() -> str:
    """A short, unique discovery tag: ``kc-<6 hex>``."""
    return f"kc-{secrets.token_hex(3)}"


def launch(
    profile: str = "",
    region: str = "",
    *,
    size_key: str = "",
    subnet_id: str = "",
    assume_yes: bool = False,
    force_new: bool = False,
    keep_on_failure: bool = False,
    hold_tunnel: bool = True,
    login_target: Optional[KiroLoginTarget] = None,
    ami_id: str = "",
    extra_packages: str = "",
    ssm_kms_key_arn: str = "",
    skip_login: bool = False,
) -> int:
    """Run the full interactive launch flow. Returns a process exit code.

    ``skip_login`` (``--no-login``) launches without the Kiro sign-in: a crew on
    another agent harness works without one, so the step is skipped, not failed.

    ``login_target`` is the Kiro identity the crew signs in as (see
    :mod:`kiro_crew.cloud.login_target`); ``None`` is Builder ID. An Identity
    Center target that arrived without its region (inherited from the local
    ``whoami``, which does not report one) is completed here — asked for
    interactively, or refused under ``assume_yes`` with the flag to pass —
    never quietly downgraded to Builder ID.

    ``subnet_id`` (``--subnet``) pins the launch to an explicit subnet instead
    of network auto-discovery — for dedicated-VPC / private-subnet setups the
    default-VPC preference would otherwise never pick. ``hold_tunnel=False``
    closes the SSM tunnel and returns instead of blocking on it — used when the
    wizard is embedded in a larger flow (``kirocrew setup``) that still has
    steps to print after this one.
    """
    cfg = LaunchState.load()
    profile = profile or cfg.profile
    region = region or cfg.region or DEFAULT_REGION
    target = login_target or KiroLoginTarget()
    if skip_login:
        ui.detail("The crew will not sign in to Kiro (--no-login).")
    elif target.is_identity_center and not target.region:
        # Inherited from the local whoami, which names the start URL but not the
        # Identity Center region. Decide BEFORE provisioning: nothing is billed
        # yet, and a launch that later cannot sign in is the expensive outcome.
        if assume_yes:
            ui.fail(
                f"This machine is signed in to {target.start_url}; pass "
                "--idp-region <identity-center-region> (or --no-inherit-identity) "
                "to launch non-interactively."
            )
            return 2
        ui.info(f"This machine's Kiro identity is IAM Identity Center at {target.start_url}.")
        while True:
            raw = ui.prompt(
                "Identity Center region for the crew's sign-in (e.g. us-east-1)", default=""
            )
            try:
                target = KiroLoginTarget.from_fields(
                    license="pro", start_url=target.start_url, region=raw
                )
                break
            except LoginTargetError as exc:
                ui.warn(str(exc))
    if skip_login:
        pass
    elif target.is_identity_center:
        ui.info(f"The crew will sign in as {target.describe()}.")
    else:
        ui.detail(
            "The crew will sign in with Builder ID (pass --identity-provider for Identity Center)."
        )
    try:
        # Before anything is recorded: a rejected value saved as the default
        # would break every bare `cloud` command.
        profile = ec2.validate_profile(profile)
        region = ec2.validate_region(region)
        if subnet_id:
            subnet_id = ec2.validate_subnet_id(subnet_id)
    except ValidationError as exc:
        # argparse can't charset-check these; surface a clean one-liner
        # instead of a traceback (launch() is also a public entrypoint).
        ui.fail(str(exc))
        return 1

    print(ui.BANNER)
    steps = ui.Steps(_TOTAL_STEPS)

    steps.step("AWS account")
    if not profile:
        ui.info("Using the AWS CLI's default credentials (no --profile).")
        ui.detail("KiroCrew never stores AWS credentials — the aws CLI resolves them.")
    with ui.Spinner("Checking AWS access…"):
        reach = iam.reachability_check(profile, region)
    if not reach["reachable"]:
        ui.fail("Could not resolve AWS credentials.")
        ui.detail(reach.get("detail", ""))
        ui.note(reach.get("note", ""))
        return 1
    who = reach["account"]
    ui.ok(f"account {who} · {region} · reachable")
    if reach.get("arn"):
        ui.detail(f"Signed in as {reach['arn']} ({_credential_source(profile)})")
    if not (
        reach["ec2_reachable"] and reach["cloudformation_reachable"] and reach["ssm_reachable"]
    ):
        ui.warn("Some services weren't reachable (EC2/CloudFormation/SSM).")
        ui.detail(
            "The launch will still try; on AccessDenied the exact missing action is reported."
        )
    if not _ensure_session_manager_plugin(assume_yes=assume_yes):
        return 1

    steps.step("Permissions")
    ui.info("Launch creates a CloudFormation stack (EC2 + IAM role + security group).")
    ui.detail("If a launch fails with AccessDenied, apply this policy and retry:")
    ui.detail("  kirocrew cloud iam-policy   → prints the least-privilege policy")
    ui.ok("Reachability confirmed (first launch is the true permission test).")

    steps.step("Deployment choice")
    try:
        result = _select_existing_launch(
            cfg,
            profile,
            region,
            assume_yes=assume_yes,
            force_new=force_new,
        )
    except AWSError as exc:
        ui.fail(str(exc))
        if exc.missing_action:
            ui.detail(f"Grant `{exc.missing_action}` (see `kirocrew cloud iam-policy`) and retry.")
        return 1

    tier = None
    if result is None:
        if force_new:
            ui.info("Creating a new cloud stack because --new was supplied.")
        if size_key:
            try:
                tier = sizes.get_tier(size_key)
            except KeyError as exc:
                # argparse `choices` gate the CLI, but the public launch()
                # entrypoint can be called with an arbitrary size_key — surface a
                # clean error instead of an uncaught KeyError traceback.
                ui.fail(str(exc).strip("'\""))
                return 1
            ui.ok(f"Size: {tier.label} — {tier.summary()}")
        elif assume_yes:
            tier = sizes.default_tier()
            ui.ok(f"Size: {tier.label} — {tier.summary()} (default)")
        else:
            opts = [(t.label, t.summary()) for t in sizes.interactive_tiers()]
            default_idx = [t.key for t in sizes.interactive_tiers()].index(sizes.DEFAULT_TIER_KEY)
            idx = ui.choose("Instance size", opts, default_index=default_idx)
            tier = sizes.interactive_tiers()[idx]
        ui.detail(
            f"~${tier.approx_usd_per_hr:.2f}/hr · "
            f"~${sizes.monthly_estimate(tier):.0f}/mo if left running "
            f"({sizes.price_basis(region)})"
        )
        # An image of the other architecture fails only at the Instance resource,
        # after the role exists; refuse it before anything is asked or created.
        if ami_id:
            try:
                ec2.assert_ami_matches_tier(ami_id, tier, profile, region)
            except AWSError as exc:
                ui.fail(str(exc))
                return 1

        # The stack is created in whatever account the aws CLI resolves, which
        # can be a different account than the user expects (a shell left
        # federated into another account). Name it and ask before the first
        # deploy, `--size` included; only `--yes` skips the question.
        if not assume_yes:
            if not ui.confirm(
                f"Create the Kiro Crew stack in AWS account {who} "
                f"({_credential_source(profile)}) and launch a {tier.label} "
                f"instance in {region}?",
                default=True,
            ):
                ui.info("Aborted — nothing was created.")
                if not sys.stdin.isatty():
                    ui.detail(
                        "Not run from a terminal: re-run the same command with --yes "
                        "to accept the defaults."
                    )
                return 0
    else:
        ui.detail("Keeping the existing stack; instance size is unchanged.")
        if subnet_id:
            if assume_yes:
                # Non-interactive: an explicitly requested pin that would be
                # silently ignored is worse than an early exit — a script that
                # passed --subnet expects the instance IN that subnet.
                ui.fail("--subnet cannot apply to the existing stack (its network is fixed).")
                ui.detail("Use `kirocrew cloud launch --new --subnet …` for a fresh instance.")
                return 1
            ui.warn("--subnet is ignored for an existing stack (its network is fixed).")
            ui.detail("Use `kirocrew cloud launch --new --subnet …` for a fresh instance.")
        # Same rule for the image and package set: both are fixed when the
        # instance is created.
        fixed = [
            f
            for f, v in (
                ("--ami", ami_id),
                ("--extra-packages", extra_packages),
                ("--ssm-kms-key", ssm_kms_key_arn),
            )
            if v
        ]
        if fixed:
            names = " / ".join(fixed)
            if assume_yes:
                ui.fail(f"{names} cannot apply to the existing stack (set at creation).")
                ui.detail(f"Use `kirocrew cloud launch --new {names} …` for a fresh instance.")
                return 1
            ui.warn(f"{names} ignored for an existing stack (set at creation).")
            ui.detail(f"Use `kirocrew cloud launch --new {names} …` for a fresh instance.")

    steps.step("Launching")
    if result is None:
        assert tier is not None
        tag = _new_tag()
        ui.info(f"CloudFormation stack: {ec2.stack_name(tag)}")
        if subnet_id:
            ui.info(f"Subnet: {subnet_id} (explicit --subnet; auto-discovery skipped)")
        if ami_id:
            ui.info(f"AMI: {ami_id} (explicit --ami)")
        if extra_packages:
            ui.info(f"Extra packages: {extra_packages}")
        if ssm_kms_key_arn:
            ui.info(f"Session Manager KMS key: {ssm_kms_key_arn} (explicit --ssm-kms-key)")
        if not _clear_prior_pointer(cfg.last_tag):
            return 1
        # Record the new tag BEFORE provisioning, so whatever ends this command (Ctrl+C, a
        # closed terminal, a failed deploy) every `cloud` verb still finds the stack. A saved
        # stack that failed or is still creating is not resumed: `_saved_launch_is_usable`.
        _record_launch(profile=profile, region=region, tag=tag)
        ui.info("Provisioning EC2 + installing KiroCrew (this takes a few minutes)…")
        try:
            result = _deploy_with_progress(
                tag=tag,
                tier=tier,
                profile=profile,
                region=region,
                subnet_id=subnet_id,
                disable_rollback=keep_on_failure,
                ami_id=ami_id,
                extra_packages=extra_packages,
                ssm_kms_key_arn=ssm_kms_key_arn,
            )
        except KeyboardInterrupt:
            # Stopping the wait does not stop CloudFormation, so say what may be left.
            _name_stack_still_creating(
                tag,
                profile,
                region,
                f"~${tier.approx_usd_per_hr:.2f}/hr ({sizes.price_basis(region)})",
            )
            raise
        except AWSError as exc:
            ui.fail(str(exc))
            if exc.missing_action:
                ui.detail(
                    f"Grant `{exc.missing_action}` (see `kirocrew cloud iam-policy`) and retry."
                )
            else:
                # Surface the detailed on-box failure and how to dig further.
                for f in ec2.get_stack_failures(tag, profile, region)[:4]:
                    ui.detail(f"  {f['resource']}: {f['reason'][:240]}")
                ui.detail(
                    "Full events: "
                    f"aws cloudformation describe-stack-events --stack-name "
                    f"{ec2.stack_name(tag)} --region {region}"
                )
                if not keep_on_failure:
                    ui.detail(
                        "To keep a failed instance for inspection instead of rolling it back, "
                        "re-run with --keep-on-failure (`kirocrew cloud launch --keep-on-failure`)."
                    )
                if _last_instance_event(tag, profile, region):
                    ui.detail(
                        "See what is known about this instance: "
                        f"kirocrew cloud status --tag {tag}{_cli_scope(profile, region)}"
                    )
            _name_stack_left_behind(tag, profile, region)
            return 1
        ui.ok(f"Instance {result.instance_id} is up and KiroCrew is healthy.")
    elif not result.instance_id and result.status == "CREATE_IN_PROGRESS":
        tag = result.tag
        ui.info(f"{result.stack_name} is still being created in AWS; waiting for it to finish…")
        try:
            _wait_for_creating_stack(tag, profile, region)
        except KeyboardInterrupt:
            _name_stack_still_creating(tag, profile, region)
            raise
        settled = _deploy_result_for_tag(tag, profile, region)
        if settled is None or not settled.instance_id or settled.status in ec2._FAILED_STATES:
            ui.fail(
                f"{result.stack_name} did not finish creating "
                f"({settled.status if settled else 'not found'})."
            )
            failures = ec2.get_stack_failures(tag, profile, region)
            if cause := ec2_failure.silent_instance(failures):
                ui.detail(f"{cause[0].upper()}{cause[1:]}.")
            for line in unfinished_setup_report(tag, profile, region):
                ui.detail(line)
            _name_stack_left_behind(tag, profile, region)
            return 1
        result = settled
        ui.ok(f"Instance {result.instance_id} is up and Kiro Crew is healthy.")
    elif not result.instance_id:
        ui.warn("Previous cloud stack exists but the instance is not ready yet.")
        ui.detail("Check progress with: kirocrew cloud status")
        return 1
    else:
        ui.ok(f"Resuming instance {result.instance_id}.")
        # A resumed stack may be STOPPED (after `kirocrew cloud stop`). All the
        # downstream steps (sign-in, tunnel) go over SSM, which fails on a
        # stopped box — so start it and wait for SSM to come back online first.
        if not _ensure_running_and_ssm_ready(result.instance_id, profile, region):
            return 1

    steps.step("Sign in to Kiro")
    instance_id = result.instance_id
    # A mismatch verified here is a verdict on the launch, not a transient
    # condition: it holds through the operational recheck below unless that
    # recheck positively confirms the right identity.
    mismatch_seen = False
    # A code shown and left unapproved under -y: the launch has just pointed at
    # `cloud login`, so the recheck below must not start a second code itself.
    code_unapproved = False
    if skip_login:
        ui.note("Skipped (--no-login). Sign in later from the crew's Settings, or run:")
        ui.detail(target.login_command())
    elif login.is_logged_in(instance_id, profile, region, target=target):
        ui.ok(f"Kiro is already signed in on the instance as {target.describe()}.")
    elif login.remote_identity_state(instance_id, profile, region, target=target) == "mismatch":
        # A resumed instance can carry a valid session for the WRONG account --
        # for any target, the Builder ID default included (an Identity Center
        # session is the wrong license and models for a Builder ID launch).
        # That is a mismatch, not "already signed in", and switching requires a
        # logout first (kiro-cli ignores a login over a live session).
        mismatch_seen = True
        ui.warn(f"The instance is signed in to a different Kiro identity than {target.describe()}.")
        ui.detail(f"To switch: {target.recovery_command()}")
    else:
        ui.info(f"Starting Kiro sign-in on the instance as {target.describe()}…")
        prompt = login.start_device_login(
            instance_id, profile, region, open_browser=True, target=target
        )
        if prompt.already_logged_in:
            ui.ok("Signed in.")
        elif prompt.url:
            if prompt.ports:
                ports = ", ".join(str(port) for port in prompt.ports)
                ui.detail(f"Forwarded Kiro sign-in callback port over SSM: {ports}")
            if prompt.browser_opened:
                ui.note(f"Opened {ui.CYAN}{prompt.url}{ui.RESET} in your browser.")
            else:
                ui.note(f"Open {ui.CYAN}{prompt.url}{ui.RESET} in your browser.")
            if prompt.code:
                ui.detail(f"Verification code: {prompt.code}")
            ui.info("Approve in the browser to finish sign-in…")
            try:
                with ui.Spinner(
                    f"Waiting for sign-in approval (up to {login.signin_wait_limit()})…"
                ) as spinner:
                    signed = login.wait_until_logged_in(
                        instance_id,
                        profile,
                        region,
                        target=target,
                        on_wait=lambda left: spinner.status(login.signin_wait_status(left)),
                    )
            finally:
                prompt.close()
            if signed:
                ui.ok("Signed in.")
            else:
                code_unapproved = True
                ui.warn(f"Sign-in not approved within {login.signin_wait_limit()}.")
                ui.detail(f"Sign in later with: {target.login_command()} (it shows a new code).")
        else:
            prompt.close()
            if prompt.identity_mismatch:
                # kiro-cli refused to sign in over a live session for the WRONG
                # identity. Verified the same as the probe above, recorded the
                # same: the recheck below must not read it down to "unsigned".
                mismatch_seen = True
                ui.warn(
                    f"The instance is signed in to a different Kiro identity than {target.describe()}."
                )
                ui.detail(f"To switch: {target.recovery_command()}")
            else:
                ui.warn("Could not start Kiro sign-in automatically.")
                ui.detail(prompt.error or login.social_login_hint(prompt))

    # Verify the box is FULLY operational — not just that the gateway serves
    # HTTP, but that a new chat will actually work (kiro-cli logged in so the
    # ACP backend can start a session). If it's not, re-login before finishing,
    # so the user never lands on a dashboard where every chat errors. A verified
    # identity MISMATCH is carried to the exit code below: the dashboard is still
    # opened and the crew registered (the named recovery needs both), but the
    # launch did not deliver the identity it was asked for and must not exit 0.
    # A skipped sign-in is not re-offered here: the check below would ask to sign
    # in again, which is the step the owner just chose to skip.
    signin_state = (
        "skipped"
        if skip_login
        else _verify_operational(
            instance_id,
            profile,
            region,
            assume_yes=assume_yes,
            login_target=target,
            relogin=not (assume_yes and code_unapproved),
        )
    )
    if mismatch_seen and signin_state != "ok":
        # The recheck did not confirm the right identity (it failed transiently,
        # or found no session it could act on). The mismatch verified a moment
        # ago stands; "unsigned" would let this launch exit 0 under the wrong
        # identity.
        signin_state = "mismatch"
    if signin_state == "unsigned":
        ui.warn(
            "Kiro backend is not signed in — new chats will error until you "
            f"sign in. Run: {target.login_command()}"
        )

    steps.step("Open the dashboard")
    try:
        conn = connect_mod.connect(instance_id, profile, region, open_browser=True)
    except AWSError as exc:
        ui.fail(f"Could not open the dashboard: {exc}")
        conn = None
    if conn and conn.url:
        if conn.browser_opened:
            ui.ok("Opening the dashboard in your browser.")
        else:
            ui.ok("Dashboard tunnel open.")
        ui.note(f"{ui.CYAN}{conn.url}{ui.RESET}")
        if not conn.browser_opened:
            ui.detail("Open this URL in your browser.")
    elif conn and conn.error:
        ui.warn("Dashboard tunnel did not become ready.")
        ui.detail(conn.error)
    # Register for the managed /instances experience (best effort). Registers
    # over the native SSM transport, so the dashboard reaches the box with no
    # SSH key / inbound port / ~/.ssh/config.
    connect_mod.register_instance(
        instance_id,
        name=f"Kiro Crew Cloud ({result.tag})",
        profile=profile,
        region=region,
    )

    # ── Done ──────────────────────────────────────────────────────────────
    print()
    dashboard_ready = bool(conn and conn.ready and conn.url)
    if signin_state == "mismatch":
        ui.fail(
            f"Kiro Crew is running on AWS, but signed in to a DIFFERENT Kiro identity than "
            f"{target.describe()} — this launch did not deliver the identity it was asked for."
        )
        ui.detail(f"Fix: {target.recovery_command()}")
    elif signin_state == "unsigned":
        # The warning above scrolls away behind the dashboard step: the summary
        # repeats it, so a reader of the last lines does not open a crew whose
        # new chats fail.
        ui.warn("Kiro Crew is running on AWS, but Kiro is not signed in — new chats will error.")
        if dashboard_ready and conn:
            ui.detail(f"Dashboard: {conn.url}")
        else:
            ui.detail("The dashboard tunnel is not open either; reopen it: kirocrew cloud connect")
        ui.detail(f"Next: sign in with {target.login_command()}")
    elif dashboard_ready:
        ui.note(f"{ui.GREEN}{ui.BOLD}KiroCrew is live on AWS.{ui.RESET}")
    else:
        ui.warn("KiroCrew is running on AWS, but the dashboard tunnel is not open.")
        ui.detail("Fix the local SSM tunnel issue, then run: kirocrew cloud connect")
    print()
    ui.note(f"{ui.BOLD}Manage it:{ui.RESET}")
    ui.detail("kirocrew cloud status            # state + cost estimate")
    ui.detail("kirocrew cloud connect           # reopen the dashboard")
    ui.detail("kirocrew cloud stop | start      # pause / resume (saves cost)")
    ui.detail("kirocrew cloud destroy           # remove EVERYTHING from AWS")
    print()

    # Keep the SSM tunnel alive so the dashboard URL we just opened keeps
    # working — the port-forward child dies the moment we return otherwise
    # (it was started with start_new_session=True and would be orphaned).
    # When embedded in `kirocrew setup` (hold_tunnel=False) we must return so
    # the outer flow can finish; close the tunnel and say how to reopen it.
    if conn and conn.ready and conn.process is not None and conn.process.poll() is None:
        if not hold_tunnel:
            conn.close()
            ui.detail("Dashboard tunnel closed — reopen anytime: kirocrew cloud connect")
        else:
            ui.detail(
                "Keeping the dashboard tunnel open — press Ctrl+C to exit "
                "(reopen later with `kirocrew cloud connect`)."
            )
            try:
                conn.process.wait()
            except KeyboardInterrupt:
                conn.close()
                ui.info("Tunnel closed. KiroCrew keeps running on AWS.")
    if signin_state == "mismatch":
        return 1
    return 0 if dashboard_ready else 1


def _ensure_session_manager_plugin(*, assume_yes: bool = False) -> bool:
    """Ensure the local Session Manager plugin needed for SSM tunnels exists."""
    if ssm.session_manager_plugin_installed():
        if (left_off := ssm.session_manager_plugin_left_off()) is not None:
            ui.warn(ssm.session_manager_plugin_left_off_message(left_off))
        else:
            ui.ok("session-manager-plugin found")
        return True
    if ssm.reinstall_cannot_clear_refusal():
        # Refused inside AWS's install tree in a way a reinstall does not clear,
        # or may not: the message names the step that does.
        ui.fail(ssm.session_manager_plugin_unavailable_message())
        return False

    ui.warn("session-manager-plugin is required for SSM dashboard tunnels.")
    if not ssm.session_manager_plugin_can_install():
        ui.detail("Kiro Crew has no built-in install for it on this system.")
    else:
        ui.detail("Kiro Crew can install AWS's official package. It needs admin rights.")
        if assume_yes or ui.confirm("Install session-manager-plugin now?", default=True):
            ui.info("Installing session-manager-plugin locally. Sudo may ask for your password.")
            result = ssm.install_session_manager_plugin()
            if result.ok:
                ui.ok(result.message or "session-manager-plugin installed")
                return True
            ui.fail("Could not install session-manager-plugin.")
            ui.detail(result.message)
    ui.fail("Launch stopped: it needs session-manager-plugin.")
    for line in ssm.session_manager_plugin_next_step("kirocrew cloud launch"):
        ui.detail(line)
    return False


def _clear_prior_pointer(previous_tag: str) -> bool:
    """Drop the pointer to the PREVIOUS stack before a new one is provisioned.

    Returns False to abort the launch. If the old pointer survived a failed write of the
    new one, a later no-``--tag`` ``cloud destroy`` would delete ``kc-old``, a stack the
    operator did not mean to touch. Clearing it first turns that failure into "no target"
    instead of "the wrong target".

    This refuses where :func:`_record_launch` only warns because a failure here could leave
    "the wrong target" and a failed record write only "no target"; nothing is provisioned
    yet, so an abort costs no stack and no bill.

    ``clear_tag`` only clears a pointer that still names *previous_tag*. When another
    launch recorded its own tag in between, the pointer is current but provisioning must
    still stop: a failed write here would leave a no-tag ``destroy`` naming that other
    launch's stack. The clear also declines when there is no pointer at all, so only a
    different NON-EMPTY tag aborts.
    """
    if not previous_tag:
        return True
    try:
        # Both values from ONE locked call, so the tag reported is the one the compare saw.
        _cleared, saved_now = LaunchState.try_clear_tag(previous_tag)
    except OSError as exc:
        ui.fail(f"Could not clear the saved pointer to '{previous_tag}': {exc}")
        ui.detail("Nothing was created, and nothing is billing.")
        ui.detail(
            f"Launching now could leave that pointer naming '{previous_tag}' while the new "
            "stack is the one that exists, and a later `kirocrew cloud destroy` without "
            f"--tag would delete '{previous_tag}'."
        )
        ui.detail("Free some disk space (or fix the file's permissions) and re-run.")
        return False
    if saved_now:
        # A refusal is not a commit: another launch recorded its own tag meanwhile. Abort,
        # since nothing is provisioned yet, and a re-run sees the current pointer.
        ui.fail(f"The saved pointer changed while this launch was starting: '{saved_now}'.")
        ui.detail("Nothing was created, and nothing is billing.")
        ui.detail(
            f"Another launch recorded '{saved_now}'. Launching now could leave that tag saved "
            "while this stack is the one that exists, and a later `kirocrew cloud destroy` "
            f"without --tag would delete '{saved_now}'."
        )
        ui.detail("Re-run `kirocrew cloud launch` to launch against the current pointer.")
        return False
    return True


def _name_stack_left_behind(tag: str, profile: str, region: str) -> None:
    """After a failed deploy, name the stack it left in the account and how to remove it.

    The command names the tag, Region and profile, so it reaches the stack even when the
    launch record could not be written. Prints nothing when the stack is absent or cannot
    be read.
    """
    try:
        stack = ec2.find_stack(tag, profile, region)
    except AWSError:
        return
    if not stack:
        return
    status = str(stack.get("StackStatus", ""))
    bills = (
        "It holds no instance, so it does not bill."
        if status == "ROLLBACK_COMPLETE"
        else "It may still be billing until you remove it."
    )
    where = _cli_scope(profile, region)
    ui.detail(f"The stack {ec2.stack_name(tag)} is still in your account ({status}). {bills}")
    ui.detail(f"Remove it with: kirocrew cloud destroy --tag {tag}{where}")


def _name_stack_still_creating(tag: str, profile: str, region: str, rate: str = "") -> None:
    """After a Ctrl+C, say the stack may still be creating and billing, and how to reach it.

    Stopping the wait does not stop CloudFormation. *rate* is the hourly price when known.
    """
    print()
    bills = (
        f"it bills {rate} while its instance runs" if rate else "it bills while its instance runs"
    )
    ui.warn(f"Stopped waiting, but AWS may still be creating {ec2.stack_name(tag)}; {bills}.")
    where = _cli_scope(profile, region)
    ui.detail(f"Check it:  kirocrew cloud status --tag {tag}{where}")
    ui.detail(f"Remove it: kirocrew cloud destroy --tag {tag}{where}")


def _record_launch(*, profile: str, region: str, tag: str) -> None:
    """Write the launch record, and never fail the command over it.

    A NEW launch calls it right before provisioning, after :func:`_clear_prior_pointer`, so a
    failure leaves "no target"; a resume calls it after it has reattached. A pointer is never
    worth failing either: aborting a new launch would stop a first launch, which has no
    pointer to clear, on a full disk or a mount without lock support, and aborting a resume
    leaves a running instance whose sign-in never happened.

    So a write failure warns and the wizard continues. Nothing is silently lost: the warning
    names the tag, Region and profile, so ``status``, ``connect`` and ``destroy`` still reach
    the stack with no pointer on disk.

    Narrow on purpose. Only `OSError` is swallowed, which is what a disk or permission
    failure raises; anything else is a defect in this code and must surface.
    """
    try:
        LaunchState.record(profile=profile, region=region, last_tag=tag)
    except OSError as exc:
        ui.warn(f"Could not save the launch record: {exc}")
        ui.detail(
            "Commands without --tag will not find it; pass "
            f"--tag {tag}{_cli_scope(profile, region)}."
        )


def _cli_scope(profile: str, region: str) -> str:
    """The ``--region``/``--profile`` flags that point a `cloud` command at this launch."""
    return f" --region {region}" + (f" --profile {profile}" if profile else "")


def _select_existing_launch(
    cfg: LaunchState,
    profile: str,
    region: str,
    *,
    assume_yes: bool = False,
    force_new: bool = False,
) -> ec2.DeployResult | None:
    """Prompt for an existing launch target, if one can be resumed."""
    if force_new:
        return None

    launches = _discover_existing_launches(cfg, profile, region)
    selected = _choose_existing_launch(launches, assume_yes=assume_yes)
    if selected is None:
        return None

    result = _resume_tag(selected.tag, profile, region)
    if result is None:
        return None
    cfg = dataclasses.replace(cfg, profile=profile, region=region, last_tag=selected.tag)
    if not selected.saved:
        # This runs after the resume has already reattached, so a write that can fail must
        # not be a write that can fail the command.
        _record_launch(profile=profile, region=region, tag=selected.tag)
    return result


def _discover_existing_launches(
    cfg: LaunchState, profile: str, region: str
) -> list[_ExistingLaunch]:
    """Find resumable stacks from saved state or CloudFormation discovery."""
    launches: list[_ExistingLaunch] = []
    seen: set[str] = set()

    if cfg.last_tag and _saved_launch_matches(cfg, profile, region):
        result = _deploy_result_for_tag(cfg.last_tag, profile, region)
        # A new launch saves its tag before provisioning, so the saved stack may have
        # failed or still be creating: only treat it as a resumable launch if it is
        # actually usable — has an instance AND is not in a failed/rolled-back terminal
        # state. A tag pointing at a ROLLBACK_COMPLETE / instance-less stack is ignored
        # (falls through to fresh discovery / a new launch) instead of being resumed and
        # aborting at "instance not ready".
        if result is not None and _saved_launch_is_usable(result):
            launches.append(
                _ExistingLaunch(
                    tag=result.tag,
                    stack_name=result.stack_name,
                    stack_status=result.status,
                    saved=True,
                )
            )
            seen.add(result.tag)

    if launches:
        return launches

    rows = ec2.list_stacks(profile, region)
    live = ec2.live_instance_tags(profile, region) if rows else set()
    where = _cli_scope(profile, region)
    for row in rows:
        tag = str(row.get("tag", ""))
        if not tag or tag in seen:
            continue
        seen.add(tag)
        stack_name = str(row.get("stack_name", ec2.stack_name(tag)))
        stack_status = str(row.get("stack_status", ""))
        why = _not_resumable_because(tag, stack_status, live)
        if why:
            # Named, not offered: it may still be billing, and it may be this
            # installation's own stack whose launch was interrupted.
            ui.detail(
                f"Not offered: {stack_name} ({why}). "
                f"Check it with `kirocrew cloud status --tag {tag}{where}`."
            )
            continue
        launches.append(_ExistingLaunch(tag=tag, stack_name=stack_name, stack_status=stack_status))
    return launches


def _not_resumable_because(tag: str, stack_status: str, live: set[str]) -> str:
    """Why a discovered stack cannot be resumed, or "" when it can.

    Resumable means neither failed nor in progress, with a live managed instance
    carrying the tag: nothing on this machine vouches for a discovered stack.
    """
    if stack_status in ec2._FAILED_STATES or stack_status.endswith("_IN_PROGRESS"):
        return stack_status
    if tag not in live:
        return "no live Kiro Crew instance"
    return ""


def _choose_existing_launch(
    launches: list[_ExistingLaunch], *, assume_yes: bool = False
) -> _ExistingLaunch | None:
    """Return the stack the user chose to keep, or None to create a new one.

    Only the saved launch is kept by default; it is always alone (see
    :func:`_discover_existing_launches`). A discovered stack is one this installation
    has no record of, possibly another person's, and keeping it makes it the stack
    ``destroy`` acts on, so it is never the default and ``--yes`` keeps none.
    """
    if not launches:
        return None
    saved = launches[0].saved

    if assume_yes:
        if saved:
            chosen = launches[0]
            ui.info(
                f"Existing KiroCrew cloud stack found: {chosen.stack_name}. "
                "Keeping it by default."
            )
            ui.detail("Use `kirocrew cloud launch --new` to create a separate instance.")
            return chosen
        tags = ", ".join(launch.tag for launch in launches)
        raise AWSError(
            f"found Kiro Crew cloud stacks this installation has no record of ({tags}); "
            "rerun interactively to choose one, or pass `kirocrew cloud launch --new` "
            "to create a separate instance"
        )

    if len(launches) == 1:
        launch = launches[0]
        idx = ui.choose(
            "Existing Kiro Crew cloud deployment",
            [
                ("Keep and resume existing", _launch_summary(launch)),
                (
                    "Create a new installation",
                    "Leaves the existing AWS stack untouched.",
                ),
            ],
            default_index=0 if saved else 1,
        )
        if idx == 0:
            return launch
        ui.info("Creating a new installation; the existing stack is unchanged.")
        return None

    options = [(f"Keep {launch.tag}", _launch_summary(launch)) for launch in launches]
    options.append(("Create a new installation", "Leaves existing AWS stacks untouched."))
    idx = ui.choose("Existing Kiro Crew cloud deployments", options, default_index=len(launches))
    if idx < len(launches):
        return launches[idx]
    ui.info("Creating a new installation; existing stacks are unchanged.")
    return None


def _launch_summary(launch: _ExistingLaunch) -> str:
    status = f" · {launch.stack_status}" if launch.stack_status else ""
    saved = " · saved" if launch.saved else ""
    return f"{launch.stack_name}{status}{saved}"


def _deploy_result_for_tag(tag: str, profile: str, region: str) -> ec2.DeployResult | None:
    st = ec2.describe(tag, profile, region)
    if not st.get("exists"):
        return None
    return ec2.DeployResult(
        tag=tag,
        stack_name=st.get("stack_name", ec2.stack_name(tag)),
        region=st.get("region", region),
        instance_id=st.get("instance_id", ""),
        public_dns=st.get("public_dns", ""),
        status=st.get("stack_status", ""),
        reused=True,
    )


def _saved_launch_matches(cfg: LaunchState, profile: str, region: str) -> bool:
    return (cfg.profile or "") == (profile or "") and (cfg.region or DEFAULT_REGION) == region


def _saved_launch_is_usable(result: ec2.DeployResult) -> bool:
    """True if a saved-tag stack is worth resuming (has an instance or is being created).

    A new launch saves ``last_tag`` before provisioning, so a launch that failed or was
    interrupted leaves it pointing at a ROLLBACK_COMPLETE / no-instance stack. Such a tag
    must NOT be presented as the resumable saved deployment — otherwise ``launch``
    resumes it and aborts at "instance not ready" instead of cleanly starting fresh.
    """
    if result.status in ec2._FAILED_STATES:
        return False
    # This installation's own launch, interrupted while AWS kept creating it: resume waits
    # for it, so a rerun neither drops its pointer nor creates a second stack.
    if result.status == "CREATE_IN_PROGRESS":
        return True
    return bool(result.instance_id)


def _resume_tag(tag: str, profile: str, region: str) -> ec2.DeployResult | None:
    result = _deploy_result_for_tag(tag, profile, region)
    if result is None:
        return None

    ui.info(f"Resuming existing CloudFormation stack: {ec2.stack_name(tag)}")
    ui.detail("Use `kirocrew cloud launch --new` to create a separate instance.")
    return result
