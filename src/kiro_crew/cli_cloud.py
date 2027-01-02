"""CLI ``kirocrew cloud`` command group — thin dispatchers into :mod:`cloud`.

Every verb here is a small wrapper that calls into the testable ``cloud/``
engine. No AWS logic lives in this file. The verbs are **human/installer
actions, never LLM tools** — they are not registered as MCP tools, and the
destructive AWS CLI verbs (``aws ec2 terminate-instances`` / ``ec2 delete-*`` /
``cloudformation delete-stack``) are blocked for the agent by the
``deniedCommands`` regexes in ``config/defaults.json`` (kiro-cli enforces them
on ``execute_bash``/``shell``), not by ``security.py``'s underscored
``BUILTIN_DENY_PATTERNS``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from kiro_crew.cloud import aws
from kiro_crew.cloud import connect as connect_mod
from kiro_crew.cloud import ec2, iam, instance_types
from kiro_crew.cloud import login as login_mod
from kiro_crew.cloud import sizes, ssm, ui, wizard
from kiro_crew.cloud.aws import AWSError, CloudActionDenied
from kiro_crew.cloud.config import DEFAULT_REGION
from kiro_crew.cloud.launch_state import LaunchState
from kiro_crew.cloud.login_target import (
    ACCOUNT_TYPE_EXTERNAL_IDP,
    KiroLoginTarget,
    LoginTargetError,
    discover_local_identity,
    lapsed_local_vault_sign_in,
    target_from_whoami,
)
from kiro_crew.deploy import engine
from kiro_crew.deploy.engine import resolve_aws_bin
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.validation import ValidationError


def _resolve(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve (profile, region) from args, falling back to the launch record.

    From ``launch_state``, not from ``cloud.json``: these two are what a LAUNCH decided, so
    they are the launch path's to write. The record falls back to the legacy fields in
    ``cloud.json`` when it holds none, so an install that predates it answers as it did.
    """
    state = LaunchState.load()
    profile = getattr(args, "profile", "") or state.profile
    region = getattr(args, "region", "") or state.region or DEFAULT_REGION
    return profile, region


def _region_is_unchosen_default(args: argparse.Namespace, region: str) -> bool:
    """Whether *region* is the default only because nothing chose one.

    ``--region`` chooses a Region, and so does a crew the last launch left on record.
    """
    return (
        not getattr(args, "region", "")
        and region == DEFAULT_REGION
        and not LaunchState.load().last_tag
    )


def _note_unchosen_region(args: argparse.Namespace, region: str, verb: str) -> None:
    """Say that an unchosen Region is the default, since no verb reads the dashboard's."""
    if _region_is_unchosen_default(args, region):
        ui.warn(f"No --region given: using Kiro Crew's default Region {region}.")
        ui.detail(
            "A Region set in the dashboard (Settings > Remote Crew) is not used here; "
            f"run `kirocrew cloud {verb} --region <region>` to use it."
        )


def _resolve_tag(args: argparse.Namespace) -> str:
    """Resolve the instance tag: explicit --tag, else the last-launched tag."""
    tag = getattr(args, "tag", "") or ""
    if tag:
        return tag
    state = LaunchState.load()
    if not state.last_tag:
        ui.fail("No instance tag given and no previous launch found.")
        ui.detail("Pass --tag <tag>, or run `kirocrew cloud list` to see instances.")
        sys.exit(1)
    return state.last_tag


def _resolve_login_target(args: argparse.Namespace, *, inherit: bool) -> "KiroLoginTarget":
    """The Kiro identity a cloud command signs the crew in as.

    Precedence: explicit ``--identity-provider`` / ``--license`` / ``--idp-region``
    flags; else (when *inherit*) the launching machine's own ``kiro-cli whoami``
    identity — an Identity Center user launching a crew almost always wants the
    crew signed in as the same organization; else the Builder ID default.

    Inheriting an Identity Center identity needs the Identity Center REGION,
    which ``whoami`` does not report. ``--idp-region`` supplies it; without one
    the target is returned with an empty region and the wizard completes it —
    interactively by asking, or under ``--yes`` by refusing with the flag to pass.
    A target is never silently downgraded to Builder ID because a field was missing,
    and never because discovery FAILED: when ``whoami`` could not run, or exited
    nonzero without an identity, the identity is unknown, and the command refuses
    until the caller names the target (``--identity-provider`` + ``--idp-region``)
    or opts out of inheritance with ``--no-inherit-identity``. A Work account is
    refused the same way. Only a ``whoami`` that ran cleanly and reported a personal
    sign-in, or none, falls through to the Builder ID default.
    """
    explicit_url = getattr(args, "identity_provider", "") or ""
    explicit_lic = getattr(args, "license", "") or ""
    explicit_reg = getattr(args, "idp_region", "") or ""
    if explicit_url or explicit_lic:
        return KiroLoginTarget.from_fields(
            license=explicit_lic, start_url=explicit_url, region=explicit_reg
        )
    # ``--idp-region`` alone is a COMPLETION of the inherited target, not a
    # replacement: it is the one field ``whoami`` cannot report. It falls
    # through to inheritance and is merged into the result below.
    inherited = KiroLoginTarget()
    if inherit:
        ident = discover_local_identity()
        if ident is None:
            raise LoginTargetError(
                "could not read this computer's Kiro sign-in (kiro-cli whoami did not run "
                "or reported an error), so the crew's identity cannot be inherited; pass "
                "--identity-provider URL --idp-region REGION to name it, or "
                "--no-inherit-identity to sign the crew in as Builder ID"
            )
        if not ident and (lapsed := lapsed_local_vault_sign_in()):
            ui.warn(lapsed)
        inherited_target = target_from_whoami(ident)
        if ident.get("account_type") == ACCOUNT_TYPE_EXTERNAL_IDP:
            raise LoginTargetError(
                "this computer uses a Work account, and a new crew can't sign in with one. "
                "For Company SSO, pass --identity-provider URL --idp-region REGION. For "
                "Builder ID, pass --no-inherit-identity"
            )
        if inherited_target is None:
            raise LoginTargetError(
                "this computer is signed in to IAM Identity Center but kiro-cli whoami reported "
                "no readable start URL, so the crew's identity cannot be inherited; pass "
                "--identity-provider URL --idp-region REGION to name it, or "
                "--no-inherit-identity to sign the crew in as Builder ID"
            )
        inherited = inherited_target
    if not explicit_reg:
        return inherited
    # A region with nothing to attach it to is still refused (strictly) — the
    # same validation the explicit branch applies.
    return KiroLoginTarget.from_fields(
        license=inherited.license, start_url=inherited.start_url, region=explicit_reg
    )


def _cloud_launch(args: argparse.Namespace) -> int:
    profile, region = _resolve(args)
    skip_login = bool(getattr(args, "no_login", False))
    try:
        # No sign-in, no identity to resolve: --no-login must not fail on a
        # local whoami it never needs.
        login_target = (
            None
            if skip_login
            else _resolve_login_target(
                args, inherit=not getattr(args, "no_inherit_identity", False)
            )
        )
    except LoginTargetError as exc:
        ui.fail(f"Kiro identity target rejected: {exc}")
        return 2
    ami_id = getattr(args, "ami", "") or ""
    # None means the flag was left out. A given value, even an empty one, is
    # checked: an empty name must not fall through to the default tier.
    instance_type_arg: str | None = getattr(args, "instance_type", None)
    instance_type = ""
    size_key: str = getattr(args, "size", "") or ""
    if instance_type_arg is not None and size_key:
        ui.fail("Invalid launch option: --instance-type and --size are alternatives; give one")
        return 2
    if instance_type_arg is not None:
        try:
            instance_type = instance_types.validate_name(instance_type_arg.strip())
        except ValueError as exc:
            ui.fail(f"Invalid launch option: {exc}")
            return 2
    try:
        if ami_id:
            ami_id = ec2.validate_ami_id(ami_id)
        extra_packages = ec2.normalize_extra_packages(getattr(args, "extra_packages", "") or "")
        ssm_kms_key_arn = getattr(args, "ssm_kms_key", "") or ""
        if ssm_kms_key_arn:
            ssm_kms_key_arn = ec2.validate_ssm_kms_key_arn(ssm_kms_key_arn)
    except ValidationError as exc:
        ui.fail(f"Invalid launch option: {exc}")
        return 2
    _note_unchosen_region(args, region, "launch")
    return wizard.launch(
        profile=profile,
        region=region,
        size_key=size_key,
        instance_type=instance_type,
        subnet_id=getattr(args, "subnet", "") or "",
        assume_yes=getattr(args, "yes", False),
        force_new=getattr(args, "new", False),
        keep_on_failure=getattr(args, "keep_on_failure", False),
        hold_tunnel=getattr(args, "hold_tunnel", True),
        login_target=login_target,
        ami_id=ami_id,
        extra_packages=extra_packages,
        ssm_kms_key_arn=ssm_kms_key_arn,
        skip_login=skip_login,
    )


# A failed call's own error that doctor's check can name the cause of: a security token the
# Region rejects, or a program (the profile's credential helper) the CLI could not start.
_DOCTOR_NAMES_CAUSE = (
    "InvalidClientTokenId",
    "UnrecognizedClientException",
    "[Errno 2]",
    "[WinError 2]",
)


def _aws_failure_line(exc: AWSError, args: argparse.Namespace) -> str:
    """What a verb prints for a failed AWS call: the plain cause `cloud doctor` gives, if any.

    Else the call's own error ("tag:GetResources failed: <stderr>"). Doctor's check runs only
    after an error it can name the cause of, so a throttle, a permission error or a timeout
    prints at once.
    """
    note = iam.plain_credential_failure(exc.returncode, exc.stderr)[1]
    if not note and any(text in exc.stderr for text in _DOCTOR_NAMES_CAUSE):
        try:
            reach = iam.reachability_check(*_resolve(args))
        except KeyboardInterrupt:
            return str(exc)  # stopped during the check: the call's own error stands
        helper = reach["credential_helper_missing"]
        if reach["cause"]:
            note = reach["note"]
        elif helper:
            note = iam.credential_helper_hint(helper)
    return note or str(exc)


def _cloud_list(args: argparse.Namespace) -> int:
    profile, region = _resolve(args)
    _note_unchosen_region(args, region, "list")
    try:
        rows = ec2.list_instances(profile, region)
    except AWSError as exc:
        ui.fail(_aws_failure_line(exc, args))
        return 1
    if not rows:
        ui.info("No KiroCrew cloud instances found.")
        ui.detail("Launch one with: kirocrew cloud launch")
        return 0
    ui.note(f"{ui.BOLD}KiroCrew cloud instances ({region}):{ui.RESET}")
    for r in rows:
        state = r.get("instance_state", "?")
        ui.note(f"  {ui.BOLD}{r['tag']}{ui.RESET}  {r['instance_id']}  {ui.DIM}{state}{ui.RESET}")
    return 0


def _cloud_status(args: argparse.Namespace) -> int:
    profile, region = _resolve(args)
    tag = _resolve_tag(args)
    st = ec2.describe(tag, profile, region)
    if not st.get("exists"):
        ui.info(f"No instance found for tag '{tag}'.")
        return 0
    ui.note(f"{ui.BOLD}{tag}{ui.RESET}")
    ui.detail(f"stack:    {st.get('stack_name', '')} ({st.get('stack_status', '')})")
    instance_id = st.get("instance_id", "")
    # No InstanceId output yet (still creating, or rolled back): the stack status says why.
    state = (st.get("instance_state") or "gone") if instance_id else st.get("stack_status", "")
    ui.detail(f"instance: {instance_id or '(id unknown)'} [{state}]")
    ui.detail(f"region:   {st.get('region', region)}")
    return 0


def _cloud_connect(args: argparse.Namespace) -> int:
    profile, region = _resolve(args)
    if not _ensure_session_manager_plugin():
        return 1
    tag = _resolve_tag(args)
    st = ec2.describe(tag, profile, region)
    if not st.get("exists") or not st.get("instance_id"):
        ui.fail(f"No running instance for tag '{tag}'.")
        # This verb addresses an EC2 crew, by tag, and a Fargate crew has no EC2
        # instance to find -- so this lookup is also how an operator holding a
        # Fargate crew arrives here. Name the surface that does reach one, rather
        # than leaving a correct but terminal answer.
        ui.detail(
            "This reaches an EC2 crew. A Fargate crew is reached from Settings > Remote Crew: "
            "its card opens the forward and shows the task's turn API URL."
        )
        return 1
    open_browser = not getattr(args, "no_browser", False)
    local_port = getattr(args, "local_port", 0) or connect_mod.DEFAULT_LOCAL_PORT
    if not 1 <= local_port <= 65535:
        ui.fail(f"--local-port must be 1-65535 (got {local_port}).")
        return 1
    try:
        conn = connect_mod.connect(
            st["instance_id"],
            profile,
            region,
            local_port=local_port,
            open_browser=open_browser,
        )
    except AWSError as exc:
        ui.fail(str(exc))
        return 1
    if conn.ready and conn.url:
        if not conn.token:
            # Tunnel is up but the token mint failed — the URL will hit the
            # dashboard's login wall. Say so instead of implying it's ready.
            ui.warn("Tunnel open, but could not mint a dashboard token.")
            ui.detail("The page will ask for a token. Retry: kirocrew cloud connect")
        elif conn.browser_opened:
            ui.ok("Dashboard tunnel open.")
        else:
            ui.ok("Dashboard tunnel open. Open this URL in your browser:")
        ui.note(f"{ui.CYAN}{conn.url}{ui.RESET}")
        ui.detail("Leave this running to keep the tunnel open; Ctrl+C to close.")
        try:
            if conn.process:
                conn.process.wait()
        except KeyboardInterrupt:
            conn.close()
            ui.info("Tunnel closed.")
    elif conn.error:
        ui.fail("Dashboard tunnel did not become ready.")
        ui.detail(conn.error)
        return 1
    else:
        ui.warn("Connected but could not mint a dashboard token.")
        return 1
    return 0


def _cloud_login(args: argparse.Namespace) -> int:
    """Sign the instance's Kiro backend in (device-code) — the backend chats need this.

    The box decides which program that is: ``kiro-cli`` on the relay route, Crew's
    own vault (``kirocrew kas login``) on the KAS bundle route, which installs no
    kiro-cli. The prompt, the identity check and the sign-out read the same here.

    Standalone re-entry for the wizard's sign-in step: after a non-interactive
    launch (``--yes``) nobody approved the browser code, so kiro-cli is logged
    out and every new chat errors with 'You are not logged in'. This drives the
    same device-code flow against an already-running instance.
    """
    profile, region = _resolve(args)
    tag = _resolve_tag(args)
    st = ec2.describe(tag, profile, region)
    if not st.get("exists") or not st.get("instance_id"):
        ui.fail(f"No running instance for tag '{tag}'.")
        return 1
    instance_id = st["instance_id"]

    try:
        target = _resolve_login_target(args, inherit=False)
    except LoginTargetError as exc:
        ui.fail(f"Kiro identity target rejected: {exc}")
        return 2

    if login_mod.is_logged_in(instance_id, profile, region, target=target):
        ui.ok(
            f"kiro-cli is already signed in on the instance as {target.describe()}. Chats should work."
        )
        return 0
    # Every target, the Builder ID default included: kiro-cli ignores a login
    # over a live session, so a flagless login onto an Identity Center session
    # would do nothing and report nothing.
    state = login_mod.remote_identity_state(instance_id, profile, region, target=target)
    if state == "mismatch":
        ui.warn(
            f"The instance is signed in to a DIFFERENT Kiro identity than {target.describe()}. "
            "Run `kirocrew cloud logout` first, then repeat this command — a "
            "login attempt against an existing session is ignored by kiro-cli."
        )
        return 1

    ui.info(f"Starting Kiro sign-in on the instance as {target.describe()}…")
    try:
        prompt = login_mod.start_device_login(
            instance_id,
            profile,
            region,
            open_browser=not getattr(args, "no_browser", False),
            target=target,
        )
    except AWSError as exc:
        ui.fail(str(exc))
        return 1
    if prompt.already_logged_in:
        ui.ok("Signed in.")
        return 0
    if not prompt.url:
        ui.fail("Could not start device sign-in on the instance.")
        ui.detail(prompt.error or login_mod.social_login_hint(prompt))
        return 1

    ui.note(f"Open this URL and approve the code:\n    {ui.CYAN}{prompt.url}{ui.RESET}")
    if prompt.code:
        ui.detail(f"Verification code: {prompt.code}")
    # Keep the login daemon polling on the box so approval completes, then wait.
    login_mod.resume_login_daemon(instance_id, profile, region, target=target)
    with ui.Spinner(
        f"Waiting for sign-in approval (up to {login_mod.signin_wait_limit()})…"
    ) as spinner:
        signed = login_mod.wait_until_logged_in(
            instance_id,
            profile,
            region,
            target=target,
            on_wait=lambda left: spinner.status(login_mod.signin_wait_status(left)),
        )
    if signed:
        ui.ok(
            "Signed in. New chats will work now — restart the gateway if a chat "
            "was already open: kirocrew cloud connect"
        )
        return 0
    ui.warn(
        "Sign-in not detected yet. Approve the code in the browser, then re-run "
        "`kirocrew cloud login`."
    )
    return 1


def _cloud_logout(args: argparse.Namespace) -> int:
    """Sign the instance's Kiro backend out — the way to switch Kiro accounts.

    ``cloud login`` short-circuits when a session already exists, so switching
    accounts otherwise means an SSM console round-trip to run ``kiro-cli
    logout`` by hand. This is that round-trip, as one verb.
    """
    profile, region = _resolve(args)
    tag = _resolve_tag(args)
    st = ec2.describe(tag, profile, region)
    if not st.get("exists") or not st.get("instance_id"):
        ui.fail(f"No running instance for tag '{tag}'.")
        return 1

    with ui.Spinner("Signing out on the instance…"):
        signed_out = login_mod.logout(st["instance_id"], profile, region)
    if not signed_out:
        ui.fail("Could not confirm the instance is signed out.")
        ui.detail("The session may still be active — retry, or check with: kirocrew cloud connect")
        return 1
    ui.ok("Signed out on the instance.")
    ui.detail("Any in-flight chats/cron sessions were stopped or will stop at their next turn.")
    ui.detail("Sign in with another account: kirocrew cloud login")
    return 0


def _cloud_stop(args: argparse.Namespace) -> int:
    profile, region = _resolve(args)
    tag = _resolve_tag(args)
    try:
        ec2.stop(tag, profile, region)
    except AWSError as exc:
        ui.fail(_aws_failure_line(exc, args))
        return 1
    ui.ok(f"Stopped '{tag}'. Compute billing paused (EBS storage still bills).")
    ui.detail("Resume with: kirocrew cloud start")
    return 0


def _cloud_start(args: argparse.Namespace) -> int:
    profile, region = _resolve(args)
    tag = _resolve_tag(args)
    try:
        ec2.start(tag, profile, region)
    except AWSError as exc:
        ui.fail(_aws_failure_line(exc, args))
        return 1
    ui.ok(f"Starting '{tag}'. It'll be reachable again shortly.")
    ui.detail("Reopen the dashboard with: kirocrew cloud connect")
    return 0


def _kept_after_destroy(st: dict[str, Any], *, no_bucket: bool = False) -> list[str]:
    """One line for each shared resource the crew used that a destroy does not delete."""
    kept = []
    if st.get("boundary_policy"):
        kept.append(f"IAM policy {st['boundary_policy']} (a permissions limit; never billed)")
    if st.get("source_bucket") and not no_bucket:
        kept.append(f"S3 bucket {st['source_bucket']} (S3 storage and request charges may apply)")
    if kept:
        kept.insert(0, "Not deleted, because the cloud crews in this AWS account share them:")
    return kept


def _cloud_destroy(args: argparse.Namespace) -> int:
    """Full uninstall / remove-from-AWS: delete the whole stack."""
    profile, region = _resolve(args)
    tag = _resolve_tag(args)

    # Before the dry run too, so it never offers to delete a stack the real run cannot find.
    st = ec2.describe(tag, profile, region)
    if not st.get("exists"):
        ui.info(f"No instance found for tag '{tag}' — nothing to remove.")
        return 0

    if getattr(args, "dry_run", False):
        res = ec2.destroy(tag, profile, region, dry_run=True)
        ui.info("Dry run — would run:")
        ui.detail("aws " + " ".join(res["argv"]))
        return 0

    ui.warn(f"This will PERMANENTLY delete the '{tag}' stack and everything in it:")
    ui.detail(
        f"instance {st.get('instance_id') or '(id unknown)'}, its IAM role, security group, "
        "and EBS volume."
    )
    ui.detail("Any data on the instance is lost. This cannot be undone.")
    for line in _kept_after_destroy(st):
        ui.detail(line)
    if not getattr(args, "yes", False):
        if not ui.confirm(f"Remove KiroCrew instance '{tag}' from AWS?", default=False):
            ui.info("Aborted — nothing was deleted.")
            return 0

    ui.detail(
        "Deleting usually takes a few minutes. AWS keeps going even if you close this terminal."
    )
    ui.detail(
        "Wait here anyway: this command's own cleanup runs only after AWS confirms the delete."
    )
    try:
        with ui.Spinner("Deleting the CloudFormation stack…"):
            res = ec2.destroy(tag, profile, region)
    except AWSError as exc:
        ui.fail(str(exc))
        return 1

    if not res.get("destroyed"):
        # Deletion did not confirm (still in progress or DELETE_FAILED). Do NOT
        # report success, do NOT clear last_tag or delete the source object, and
        # exit non-zero — otherwise automation would assume teardown finished
        # while AWS resources may still be billing.
        ui.warn("Delete started but did not confirm completion — resources may still exist.")
        ui.detail("Check `kirocrew cloud status` (and the AWS console); re-run destroy if needed.")
        return 1

    # Confirmed deleted — now it's safe to drop the local Instances
    # registration, the uploaded source object, and the last_tag pointer so
    # nothing is left behind after the remove.
    if st.get("instance_id"):
        connect_mod.unregister_instance(st["instance_id"])
    from kiro_crew.cloud import source as source_mod

    try:
        src = source_mod.delete_source(tag, profile, region)
    except Exception as exc:  # pragma: no cover - defensive
        src = {"removed": False, "uri": "", "error": str(exc)}
    if not src.get("removed"):
        # The stack is gone but the private source tarball may remain (and keep
        # costing storage). Surface it with the exact manual cleanup command
        # rather than swallowing the failure.
        ui.warn("Stack deleted, but the uploaded source object could not be removed.")
        if src.get("uri"):
            ui.detail(f"Remove it manually: aws s3 rm {src['uri']}")
        if src.get("error"):
            ui.detail(src["error"])
    # The launch RECORD, not the operator's configuration: this command owns the pointer to
    # the stack it just deleted and owns nothing in `cloud.json`.
    #
    # The precondition travels with the clear because this command owns the pointer only
    # while it still names the stack it deleted: a launch that recorded its own tag in
    # between must not have that pointer wiped by a command which never saw it.
    #
    # The RETURN is deliberately ignored here, and by the same test that makes a declined
    # clear abort a LAUNCH: if this command carries on, whose stack does a later no-tag
    # destroy name? A declined clear means the pointer now names the concurrent launch's own
    # live stack, which is the correct pointer for it -- so carrying on is right, and there is
    # nothing after this line but the success message. On the launch side the answer is the
    # opposite, because provisioning would then make the saved tag name someone else's stack.
    #
    # A write FAILURE is not an error here either, and it is the same decision
    # `wizard._record_launch` already makes on the launch side. The stack is gone by now, so a
    # full disk, a read-only filesystem or a lock that could not be taken must not turn a
    # completed removal into a traceback and a non-zero exit: the AWS work cannot be retried,
    # and automation reading that exit code would conclude the teardown failed while the
    # resources are actually deleted. What is left behind is a stale pointer, so the warning
    # names it rather than swallowing it.
    try:
        LaunchState.clear_tag(tag)
    except OSError as exc:
        ui.warn(f"Removed the stack, but could not clear the saved pointer to it: {exc}")
        ui.detail("The pointer is stale, not harmful: `kirocrew cloud list` shows what exists.")

    kept = _kept_after_destroy(st, no_bucket=bool(src.get("no_bucket")))
    if not src.get("removed"):
        ui.ok(f"Removed the '{tag}' stack. The source object above may remain.")
    elif kept:
        ui.ok(f"Removed '{tag}' and everything in its stack. You won't be billed for it.")
    else:
        ui.ok(f"Removed '{tag}' — all AWS resources deleted. You won't be billed for it.")
    for line in kept:
        ui.detail(line)
    return 0


def _cloud_iam_policy(args: argparse.Namespace) -> int:
    """Print the launcher policy, or with ``--host-policies`` its addendum.

    stdout stays one JSON document either way, so it can be piped straight into
    ``aws iam create-policy``. When the edition adds host policies, the plain form
    says on stderr that a second policy is needed and how to print it, and the
    ``--host-policies`` form says there when the addendum had no room for the read
    a launch uses to check that the account holds them.
    """
    if getattr(args, "lane", "") == LIGHTSAIL_LANE:
        if getattr(args, "host_policies", False):
            # The Lightsail lane attaches no host policy: its documents are --part's.
            ui.fail("--host-policies is the EC2 lane's: drop it, or drop --lane aws_lightsail.")
            return 2
        return _lightsail_iam_document(args)
    if getattr(args, "part", "") in ("node-trust", "node-policy"):
        # A part names one of the Lightsail lane's documents: printing the EC2 policy in
        # its place would put the launcher's grants on the node role.
        ui.fail("--part names a Lightsail document: add --lane aws_lightsail.")
        return 2
    want_addendum = getattr(args, "host_policies", False)
    if not want_addendum:
        # The main policy does not depend on the edition seam, so it is printed
        # even when the addendum below cannot be built.
        print(iam.policy_json())
    try:
        addendum = iam.host_policy_document()
    except AWSError as exc:
        # stderr, so stdout stays the one JSON document already printed.
        print(str(exc), file=sys.stderr)
        return 1
    if want_addendum:
        if addendum is None:
            ui.fail("This build adds no host policies, so there is no second policy to apply.")
            return 1
        print(json.dumps(addendum, indent=2))
        if not iam.grants_host_policy_read(addendum):
            print(
                "This build's host policy ARNs are too long for this policy to also let "
                "the launcher read them within IAM's policy size limit, so it grants only "
                "the attach. A launch therefore cannot check first that the account holds "
                "them, and CloudFormation's attach still fails if one is missing. To get "
                "that check, grant iam:GetPolicy on exactly these ARNs in a separate policy.",
                file=sys.stderr,
            )
        return 0
    if addendum is not None:
        print(
            "This build also attaches host policies to each instance role. Apply a "
            "second policy from `kirocrew cloud iam-policy --host-policies` beside this one.",
            file=sys.stderr,
        )
    return 0


#: ``--lane`` value that prints the Lightsail lane's documents instead of the EC2 ones.
LIGHTSAIL_LANE = "aws_lightsail"


def _lightsail_iam_document(args: argparse.Namespace) -> int:
    """Print one of the Lightsail lane's three documents (``cloud/iam_lightsail.py``).

    ``launcher`` is the customer-managed policy for the launch profile's principal;
    ``node-trust`` and ``node-policy`` make the role a host's agent registers under. Both
    name this account, so they read the profile.
    """
    from kiro_crew.cloud import iam_lightsail

    part = getattr(args, "part", "") or "launcher"
    if part in ("node-trust", "node-policy"):
        try:
            ident = aws.checked_json(
                ["sts", "get-caller-identity"],
                *_resolve(args),
                action="sts:GetCallerIdentity",
            )
        except AWSError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        account = str(ident.get("Account", "")) if isinstance(ident, dict) else ""
        if not account:
            ui.fail("Could not read this profile's AWS account, which the node role names.")
            return 1
        if part == "node-policy":
            print(json.dumps(iam_lightsail.node_policy_document(account), indent=2))
        else:
            print(json.dumps(iam_lightsail.node_trust_document(account), indent=2))
        return 0
    print(json.dumps(iam_lightsail.launcher_policy_document(), indent=2))
    print(
        f"A Lightsail host's agent also needs the role {iam_lightsail.NODE_ROLE_NAME}: "
        "create it once, at the root path (no --path), with the trust policy from "
        "`kirocrew cloud iam-policy --lane aws_lightsail --part node-trust` and the inline "
        f"policy {iam_lightsail.NODE_POLICY_NAME} from "
        "`kirocrew cloud iam-policy --lane aws_lightsail --part node-policy`, and attach "
        "nothing else to it. If this principal also carries the EC2 launcher policy, "
        "apply its current text too: an older copy refuses this lane's port forwards.",
        file=sys.stderr,
    )
    return 0


def _cloud_iam_boundary(args: argparse.Namespace) -> int:
    """Pre-create the shared, immutable permissions boundaries (admin step).

    Creates all three boundaries the launcher policy's
    ``IamInstanceBoundaryCreateOnce`` statement names: the EC2 instance ceiling
    (``kirocrew-ec2-boundary``) and the two Fargate crew ceilings
    (``kirocrew-crew-boundary`` for the task role, ``kirocrew-crew-exec-boundary``
    for the execution role). Normally a launch auto-creates the boundary it needs
    (the statement grants ``iam:CreatePolicy`` plus the two read verbs,
    ``iam:GetPolicy`` and ``iam:GetPolicyVersion``, on those exact names).
    Operators who want to eliminate the first-write race entirely run this ONCE as
    an admin, then remove the ``iam:CreatePolicy`` action from that statement —
    the launcher then only *references* the boundary ARNs, never creates them.
    That removal is safe only once ALL three exist, because the one statement
    covers all three names; a boundary still missing when the action goes would
    have no principal left that may create it. The statement's ``iam:GetPolicy``
    and ``iam:GetPolicyVersion`` grants stay: every launch reads its boundary to
    verify the content before reusing it.

    Each boundary goes through the same create-once-and-verify sequence a launch
    uses, so the step is idempotent (an existing boundary whose content matches is
    left untouched, never re-versioned) and refuses a drifted one the same way. The
    three are attempted independently, so one refusal still reports the state of
    the other two; the exit status is non-zero when any of them is not ready.
    """
    from kiro_crew.cloud import source as source_mod

    profile, region = _resolve(args)
    if getattr(args, "upgrade", False):
        return _cloud_iam_boundary_upgrade(args, profile, region)
    boundaries = [
        ("Instance permissions boundary", source_mod.ensure_instance_boundary),
        ("Fargate crew task-role boundary", source_mod.ensure_crew_boundary),
        ("Fargate crew execution-role boundary", source_mod.ensure_crew_exec_boundary),
    ]
    # Opt-in only: without --ssm-kms this step creates exactly the three
    # boundaries above. This admin step is the one caller that may create the
    # KMS-session boundary; a launch only verifies it.
    if getattr(args, "ssm_kms", False):

        def _ensure_kms(profile: str = "", region: str = "") -> str:
            return source_mod.ensure_instance_kms_boundary(profile, region, create=True)

        boundaries.append(("KMS-session instance boundary", _ensure_kms))
    failed = False
    for label, ensure in boundaries:
        try:
            arn = ensure(profile, region)
        except AWSError as exc:
            failed = True
            ui.fail(str(exc))
            if exc.missing_action:
                ui.detail(f"Grant `{exc.missing_action}` and retry.")
            # Every boundary ARN embeds the account id, so a failure to resolve it
            # fails the remaining boundaries identically; say it once.
            if exc.action == "sts:GetCallerIdentity":
                break
            continue
        ui.ok(f"{label} ready: {arn}")
    if failed:
        ui.detail(
            "Keep the iam:CreatePolicy action in the IamInstanceBoundaryCreateOnce "
            "statement in the applied launcher policy (the one `kirocrew cloud "
            "iam-policy` prints) until every boundary above is ready, then re-run "
            "this step."
        )
        return 1
    ui.detail(
        "They are immutable and shared by every launch. To fully close the "
        "first-write race, remove the iam:CreatePolicy action from the "
        "IamInstanceBoundaryCreateOnce statement in the applied launcher policy "
        "now that all three boundaries exist. Keep the statement's read verbs — "
        "every launch reads its boundary to verify it."
    )
    return 0


def _cloud_iam_boundary_upgrade(args: argparse.Namespace, profile: str, region: str) -> int:
    """`iam-boundary --upgrade`: re-version boundaries an earlier build created (admin).

    Needed once per account when this build's instance boundary carries the
    edition's ``cloud_instance_policy`` statements and the account's boundary was
    created without them; a launch refuses it until then and names this step.
    Only a boundary holding exactly that earlier document is changed. A missing
    or hand-edited one is reported and left alone.
    """
    from kiro_crew.cloud import source as source_mod

    targets = [("Instance permissions boundary", False)]
    if getattr(args, "ssm_kms", False):
        targets.append(("KMS-session instance boundary", True))
    failed = False
    for label, kms in targets:
        try:
            outcome = source_mod.upgrade_instance_boundary(profile, region, kms=kms)
        except AWSError as exc:
            failed = True
            ui.fail(str(exc))
            if exc.missing_action:
                ui.detail(f"Grant `{exc.missing_action}` and retry.")
            if exc.action == "sts:GetCallerIdentity":
                break
            continue
        if outcome == source_mod.UPGRADE_UPGRADED:
            ui.ok(f"{label} upgraded to this build's document.")
        else:
            ui.ok(f"{label} already holds this build's document; nothing changed.")
    return 1 if failed else 0


def _cloud_doctor(args: argparse.Namespace) -> int:
    """Read-only diagnostics for the cloud launcher prerequisites."""
    import shutil

    profile, region = _resolve(args)
    ui.note(f"{ui.BOLD}KiroCrew cloud — diagnostics{ui.RESET}")
    # Every ✗ line sets this, so a script can gate on the exit code. A service
    # that is not reachable stays a ⚠: the launch still tries it.
    failed = False
    # Client prerequisites. Probe the exact binary resolved spawn sites execute
    # (the shared deploy-engine resolver), so the doctor's verdict agrees with
    # what `kirocrew cloud` commands actually run under a GUI-launched
    # gateway's minimal PATH.
    cli_refusal = None
    cli_not_found = False
    if shutil.which(resolve_aws_bin()):
        ui.ok("aws CLI found")
    elif (cli_refusal := ssm.aws_cli_refusal()) is not None:
        # Found but refused: the install link would put the same refused file back.
        failed = True
        ui.fail(f"aws CLI found at {cli_refusal.path} but refused: {cli_refusal.reason}")
        for path, reason in ssm.refused_components_to_name(cli_refusal):
            ui.detail(f"Refused: {path}: {reason}")
        ui.detail(ssm.REFUSAL_NEXT_STEP.get(cli_refusal.code, ssm.REFUSAL_NEXT_STEP[""]))
    else:
        failed = True
        cli_not_found = True
        ui.fail(f"aws CLI not found — install it ({aws.AWS_CLI_INSTALL_URL})")
    if ssm.session_manager_plugin_installed():
        if (left_off := ssm.session_manager_plugin_left_off()) is not None:
            # Accepted, yet the children that run it by name do not find it. A warning:
            # launch still goes ahead, as it does for an unreachable service below.
            ui.warn(ssm.session_manager_plugin_left_off_message(left_off))
        elif (elsewhere := _plugin_left_off_without_install_dirs()) is not None:
            # Found here, yet a gateway started without the install dirs on its PATH
            # (from the Dock, say) leaves the folder off its children's PATH.
            ui.warn(
                "session-manager-plugin found on this terminal's PATH, but a gateway started "
                f"with a PATH that lacks {elsewhere.directory} does not find it, because it "
                "leaves that folder off the PATH it gives its aws and ssh programs. What the "
                f"folder check found: {elsewhere.reason}."
            )
            ui.detail(
                "A gateway started from this terminal finds it. For one started without that "
                "folder, ask the administrator of the computer that runs the gateway to "
                + ssm.left_off_step(f"the folder {elsewhere.directory}")
            )
        else:
            ui.ok("session-manager-plugin found")
    elif (refusal := ssm.session_manager_plugin_refusal()) is not None:
        failed = True
        ui.fail(f"session-manager-plugin found at {refusal.path} but refused: {refusal.reason}")
        for path, reason in ssm.refused_components_to_name(refusal):
            ui.detail(f"Refused: {path}: {reason}")
        for path, reason in refusal.other_copies:
            ui.detail(f"Also refused: {path}: {reason}")
        if refusal.remedy_command:
            # Making the tree root-owned turns whatever binary is in it into an
            # accepted credential receiver, so the user confirms it is AWS's first.
            ui.detail(
                "If you did not install it from AWS yourself, or are not sure, reinstall "
                "it from AWS first."
            )
            ui.detail(
                f"Then make its install directory root-owned and rerun: {refusal.remedy_command}"
            )
        else:
            ui.detail(ssm.REFUSAL_NEXT_STEP.get(refusal.code, ssm.REFUSAL_NEXT_STEP[""]))
    else:
        failed = True
        ui.fail("session-manager-plugin not found — `kirocrew cloud launch` needs it")
        if install := ssm.session_manager_plugin_install_command():
            ui.detail(f"Install it with: {install}")
            ui.detail("Then rerun `kirocrew cloud doctor`.")
        else:
            ui.detail(
                ssm.session_manager_plugin_install_hint(retry="rerun `kirocrew cloud doctor`")
            )
    # AWS reachability.
    reach = iam.reachability_check(profile, region)
    if reach["reachable"]:
        ui.ok(f"AWS reachable — account {reach['account']} · {region}")
        if _region_is_unchosen_default(args, region):
            configured = aws.configured_region(profile)
            if configured and configured != region:
                ui.warn(
                    f"Your AWS profile sets Region {configured}; Kiro Crew uses its default "
                    f"{region} unless you pass --region {configured}."
                )
        for svc in ("ec2", "cloudformation", "ssm"):
            key = f"{svc}_reachable"
            (ui.ok if reach[key] else ui.warn)(
                f"{svc}: {'reachable' if reach[key] else 'not reachable'}"
            )
    else:
        failed = True
        ui.fail("AWS not reachable")
        # With the CLI refused, the profile was never checked: the note's
        # credential or helper advice would send the user to the wrong fix.
        if cli_refusal is not None:
            ui.detail("The aws CLI above was refused, so the profile was not checked.")
        elif not (cli_not_found and reach.get("cause") == "cli_missing"):
            # A CLI the check above did not find was already named, with its install link.
            ui.detail(reach.get("note", ""))
    return 1 if failed else 0


def _plugin_left_off_without_install_dirs() -> engine.AwsToolLeftOff | None:
    """The plugin's left-off answer for a gateway whose PATH is this one minus the
    install dirs, after the sweep a gateway runs before ssh. None when this PATH
    holds none of them (the doctor's own answer is that gateway's then) or not the
    folder it names (the warning's "found on this terminal's PATH" would be false)."""
    here = os.environ.get("PATH", "")
    path = engine.path_without_aws_bin_dirs()
    if path == here:
        return None
    engine.refresh_aws_tool_trust()
    left_off = engine.aws_tool_left_off("session-manager-plugin", path)
    on_path = {os.path.normcase(os.path.normpath(e)) for e in here.split(os.pathsep) if e}
    if left_off and os.path.normcase(os.path.normpath(left_off.directory)) in on_path:
        return left_off
    return None


def _ensure_session_manager_plugin() -> bool:
    """Install the local Session Manager plugin when a cloud command needs SSM tunnels."""
    if ssm.session_manager_plugin_installed():
        if (left_off := ssm.session_manager_plugin_left_off()) is not None:
            ui.warn(ssm.session_manager_plugin_left_off_message(left_off))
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
        if ui.confirm("Install session-manager-plugin now?", default=True):
            ui.info("Installing session-manager-plugin locally. Sudo may ask for your password.")
            result = ssm.install_session_manager_plugin()
            if result.ok:
                ui.ok(result.message or "session-manager-plugin installed")
                return True
            ui.fail("Could not install session-manager-plugin.")
            ui.detail(result.message)
    ui.fail("Cannot connect: it needs session-manager-plugin.")
    for line in ssm.session_manager_plugin_next_step("kirocrew cloud connect"):
        ui.detail(line)
    return False


_DISPATCH = {
    "launch": _cloud_launch,
    "list": _cloud_list,
    "status": _cloud_status,
    "connect": _cloud_connect,
    # `tunnel` is a clear standalone alias for `connect` — open the dashboard
    # SSM tunnel any time, independent of the launch/setup flow.
    "tunnel": _cloud_connect,
    "login": _cloud_login,
    "logout": _cloud_logout,
    "stop": _cloud_stop,
    "start": _cloud_start,
    "destroy": _cloud_destroy,
    "iam-policy": _cloud_iam_policy,
    "iam-boundary": _cloud_iam_boundary,
    "doctor": _cloud_doctor,
}


def handle_cloud(args: argparse.Namespace) -> int:
    """Entry point for ``kirocrew cloud <action>``."""
    action = getattr(args, "cloud_action", None)
    if not action:
        ui.note(f"{ui.BOLD}kirocrew cloud{ui.RESET} — run KiroCrew on your own AWS EC2")
        print()
        ui.detail("launch      Provision + configure an instance (interactive)")
        ui.detail("list        List your KiroCrew cloud instances")
        ui.detail("status      Show one instance's state")
        ui.detail("connect     Open the dashboard over an SSM tunnel (alias: tunnel)")
        ui.detail("login       Sign Kiro in on the instance (fixes chat errors)")
        ui.detail("logout      Sign Kiro out on the instance (switch Kiro account)")
        ui.detail("stop|start  Pause / resume (save cost)")
        ui.detail("destroy     Remove everything from AWS")
        ui.detail("iam-policy  Print the least-privilege IAM policy to apply")
        ui.detail("iam-boundary Pre-create the EC2 + Fargate permissions boundaries (admin)")
        ui.detail("doctor      Check cloud prerequisites + AWS reachability")
        return 0
    fn = _DISPATCH.get(action)
    if not fn:
        ui.fail(f"unknown cloud action: {action}")
        return 1
    try:
        return fn(args)
    except SandboxCeilingUnsealable as exc:
        # The launch record is reachable under a second name, refused where a verb consumes
        # its tag (``LaunchState.load``). A real refusal and it stays -- the tag decides which
        # stack ``destroy --yes`` deletes -- but it describes a HOST setup, so it belongs to
        # the operator to fix and the message names the file, the shape and the one command.
        # Caught for the whole dispatch table rather than per verb: every verb resolves the
        # tag or the region through that read, ``launch`` re-attaches through it too, and a
        # verb added later would otherwise print a traceback until someone noticed.
        # Escaped here as well as in the builders, exactly as ``cli_chat`` does: this
        # handler prints ANY builder of the exception, including ones in modules it does
        # not own, and ``ui.fail`` writes straight to the terminal. Escaping at each
        # builder keeps a new SINK safe; escaping at the sink keeps a new BUILDER safe.
        ui.fail(safe_terminal_line(str(exc)))
        return 1
    except SandboxUnavailableError as exc:
        # No OS-level sandbox backend on this host, so wrap_argv fail-closed
        # before the very first `aws` call the launch path makes (every cloud
        # verb runs its CLI through cloud.aws.run_aws -> wrap_argv). The spawn
        # cannot be safely isolated and the sandbox requirement stands -- cloud
        # launch still refuses -- but the refusal must read as the clean,
        # host-setup one-liner the sibling sandbox errors print, not a raw
        # traceback. Caught for the whole dispatch table, like
        # SandboxCeilingUnsealable above: any verb reaching run_aws can raise it.
        # safe_terminal_line because the message carries host-diagnostic probe
        # text (a filename, an errno) written straight to the terminal.
        ui.fail(safe_terminal_line(str(exc)))
        return 1
    except CloudActionDenied as exc:
        # A mutating cloud verb was reached from an agent session (the in-layer
        # preflight fired). Human/installer action only.
        ui.fail(str(exc))
        return 1
    except ValidationError as exc:
        # A malformed user-typed value (e.g. --tag with bad charset) — show the
        # clean one-liner every action gets for AWSError, not a raw traceback.
        ui.fail(str(exc))
        return 1
    except AWSError as exc:
        # Safety net for AWS failures outside an action's own try/except
        # (e.g. the ec2.describe() lookups in status/connect/login) — expired
        # SSO or throttling must render the clean one-liner, not a traceback.
        ui.fail(_aws_failure_line(exc, args))
        return 1
    except KeyboardInterrupt:
        print()
        ui.info("Interrupted.")
        return 130


def add_size_choices() -> list[str]:
    """Valid --size values for the argparse choices list."""
    return list(sizes.TIERS_BY_KEY)
