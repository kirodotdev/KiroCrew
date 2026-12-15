"""Access rows of ``kirocrew doctor``: session signing, dashboard signing key, hook
auto-approve, credentials.

Three are advisory: each fail-closed answer is the intended posture, so none of
them joins the issues that decide the exit code. The dashboard signing-key row is
the exception, for three states. A ``short`` key is what the gateway boot preflight
refuses, so one this process is not refused opening joins ``issues`` and
``kirocrew doctor && kirocrew gateway`` stops where the boot would. A whole key this
process may not open, or one it cannot stat, joins too: the gateway can then start
on an ephemeral secret that logs every dashboard session out at each restart.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import cli_doctor
from kiro_crew.doctor_checks import render


def _doctor_trust_root() -> None:
    """Report whether session identities can be signed, and from which file.

    A gateway whose SEL trust root stops resolving keeps signing its audit
    chain from bytes cached at init, so nothing looks wrong — while every
    ``session_pid`` mapping goes out unsigned and the MCP tools that need a
    verified session are refused. Publication logs that once per process, but
    only once a session is actually claimed; asking here needs no claim.

    Read-only on purpose: it never constructs ``SecurityEventLog``, so a
    missing key is reported rather than created as a side effect of the
    question.
    """
    ok, key_path = cli_doctor.signing_health()
    if ok:
        print(f"  trust root:  ✅ {key_path}")
        return
    if not key_path.parent.is_dir():
        # The trust dir and the key are created together, on the first
        # SecurityEventLog init. Neither present means no instance has ever run
        # against this home — a fresh install, not a broken one.
        print(f"  trust root:  ⏹ {key_path} not created yet (the gateway writes it on first start)")
        return
    print(f"  ⚠ trust root: {key_path} is unreadable or shorter than 32 bytes.")
    print("               Session identities go out unsigned, so sub-agent " "dispatch and memory")
    print("               writes are refused in sandboxed sessions. Restore the " "key file, or")
    print("               restart the gateway if another process relocated it.")


def _doctor_signing_key(issues: list[str]) -> None:
    """Report the dashboard signing key file's shape: present, absent, or too short.

    A ``token_signing.key`` shorter than 32 bytes is never accepted, so the
    gateway refuses to start on it (see ``slack.gateway.signing_key_preflight``)
    and prints the manual repair steps. This reports the same state where the
    operator is already looking, with the same steps.

    Read-only, like the trust-root check above: ``lstat`` only, never creates or
    moves the file. The macOS kernel's Seatbelt verdict is passed in as extra
    confinement evidence, because ``cli.main()`` pops the launcher marker before
    this runs and the key module's own probe covers only Linux.
    """
    # Read at call time, not bound at module scope: a family binds no project module
    # but the facade (test_cli_doctor_refactor_family_reads.py).
    from kiro_crew.dashboard import token_secret

    # Two bits, same as the boot preflight: a FOREIGN macOS Seatbelt sandbox (which
    # can leave the key readable) must not report a truncated host key as masked, so
    # the open-refusal cross-check applies ONLY when the sole confinement signal is
    # the Seatbelt verdict. Inside Kiro Crew's own sandbox the key is masked whatever
    # its readability (the Linux mask can fall back to a readable empty stand-in).
    confined = cli_doctor.sandbox.agent_confinement_evidence() is not None
    state, key_path = token_secret.signing_key_health(
        confined=confined,
        require_denied_open=confined and not cli_doctor.sandbox.agent_confinement_is_kirocrew_own(),
    )
    if state == "masked":
        # The agent sandbox bind-mounts an empty file over the key, so a size read
        # here would say "truncated" about a healthy key and hand back a remedy
        # that deletes the real one by hand. Say it cannot be seen from here instead.
        print(
            f"  signing key: ⏹ {key_path} is masked inside the agent sandbox; run doctor from the host"
        )
        return
    if state == "ok" and token_secret.open_is_denied(key_path):
        # A whole key this process may not open: the boot's load falls back to an
        # ephemeral secret on it and the gateway still starts, logging every
        # dashboard session out at each restart. Doctor counts it so the operator
        # fixes the mode instead. Never removed.
        issues.append("token signing key cannot be read; the gateway starts on an ephemeral secret")
        print(f"  ⚠ signing key: {key_path} exists but this process cannot open it.")
        print("               The gateway starts on an ephemeral secret instead, which logs")
        print("               every dashboard session out at each restart. Check its owner")
        print("               and mode (a regular file, mode 0600, owned by the gateway's user).")
        return
    if state == "ok":
        print(f"  signing key: ✅ {key_path} (regular file, at least 32 bytes)")
        return
    if state == "unstatable":
        # The lstat itself failed (EIO, ESTALE on a network mount). If the boot's
        # load cannot read past it either, the gateway starts on an ephemeral
        # secret, so it is counted.
        issues.append(
            "token signing key cannot be stat'ed; the gateway may start on an ephemeral secret"
        )
        print(f"  ⚠ signing key: {key_path} could not be stat'ed (an I/O or mount error).")
        print("               If the gateway cannot read the key either, it starts on an")
        print("               ephemeral secret that logs every dashboard session out.")
        print("               Check that the data home is reachable, then retry.")
        return
    if state == "absent":
        print(f"  signing key: ⏹ {key_path} not created yet (the gateway writes it on first start)")
        return
    if state == "short" and token_secret.open_is_denied(key_path):
        # Short AND unreadable by this process: inside an agent sandbox whose
        # confinement signals both missed, this is the mode-0 mask, and a removal
        # step relayed from here would destroy the healthy host key. On the host
        # it is a truncated key nobody can read. The two cannot be told apart from
        # here, so nothing is removed and it is not counted as an issue: counting
        # it would fail doctor against a healthy key in the sandbox case. The boot
        # preflight, which runs outside the sandbox, still refuses a real one.
        print(f"  ⚠ signing key: {key_path} is shorter than 32 bytes and this process")
        print("               cannot open it. Inside an agent sandbox this is the mask over")
        print("               the real key: run doctor from the host. On the host, check the")
        print("               file's owner and mode before changing anything.")
        return
    if state == "short":
        # Counted as an issue so `kirocrew doctor && kirocrew gateway` stops here
        # with a non-zero exit: this is the exact state the boot preflight refuses.
        issues.append("token signing key is truncated; the gateway refuses to start on it")
        print(f"  ⚠ signing key: {key_path} is shorter than 32 bytes (a truncated create or copy).")
        print("               The gateway refuses to start on it; every restart would otherwise")
        print("               log every dashboard session out. Repair it by hand:")
        for step in token_secret.signing_key_remedy(
            key_path, cli_doctor.common_service.restart_command_hint()
        ):
            print(f"               {step}")
        return
    print(f"  ⚠ signing key: {key_path} is not a regular file or cannot be read.")
    print("               Restore the key file, or remove the link or directory at that path.")


def _doctor_name_grant_platform_scope() -> None:
    """Report whether hook auto-approve can be satisfied on this host.

    A user reading decline lines in the log cannot tell a host-wide reason from
    their own misconfiguration; what they would have to read to find out is the
    source of :mod:`kiro_crew.name_grant`. This says it where they are already
    looking for what their install can and cannot do. Three answers:

    * the platform-scope code (Windows could not report the Documents folder,
      so the PowerShell profile check cannot run) -- a property of the host;
    * a Windows environment refusal (a per-user PowerShell profile exists) --
      the user can act on it, so the path is printed;
    * or grants can be satisfied.

    Not a failure, so it never joins *issues*: each fail-closed answer is the
    intended posture. Imported locally to keep ``kirocrew doctor`` from pulling
    a security module in on every invocation just to print one row.
    """

    from kiro_crew import name_grant

    notice = name_grant.platform_scope_notice()
    if notice is not None:
        print(f"  hook auto-approve:  ⏹ declined on this host ({notice})")
        render._print_wrapped(
            "This is the platform's scope, not your configuration. Windows could "
            "not report where the user's Documents folder is, so this check cannot "
            "tell whether a PowerShell profile runs before each command and "
            "declines every name grant, except in chats whose agent shell is known "
            "to start without loading a profile. Hooks that auto-approve on macOS and "
            "Linux go to the approval card instead."
        )
        return
    refusal = name_grant.environment_refusal()
    if refusal is not None:
        print(f"  hook auto-approve:  ⚠ declined by this environment ({refusal.code})")
        # The profile is the one state with a remedy a user can be told in a
        # word. The others -- a relative `PATH` entry, an inherited `BASH_ENV`
        # or exported shell functions -- are named in the detail, which says
        # which one it is; a generic sentence there beats naming the wrong file.
        # Exported functions are then listed by name, so a user can find what set them.
        keep: tuple[str, ...] = ()
        if cli_doctor.platform_compat.IS_WINDOWS and refusal.code == name_grant.AMBIGUOUS_ENV:
            remedy = (
                "chats whose agent shell is known to start without loading a profile "
                "are not refused for it; elsewhere, remove or rename the profile to "
                "restore them."
            )
            # The detail names the profile to remove, and a Documents folder can hold
            # a space (OneDrive's "OneDrive - <Org>"), so its path prints whole.
            keep = cli_doctor.platform_compat.windows_powershell_profile_paths() or ()
        else:
            remedy = "clear the environment state named above to restore them."
            if refusal.code == name_grant.AMBIGUOUS_ENV:
                remedy += _exported_functions_note()
                keep = ("unset -f which",)
        render._print_wrapped(
            refusal.detail + ". Hooks that would auto-approve go to the approval "
            "card while this holds; " + remedy,
            keep=keep,
        )
        return
    print("  hook auto-approve:  ✅ name grants can be satisfied on this platform")


def _exported_functions_note() -> str:
    """The exported shell functions this environment holds, as a sentence for the row.

    The refusal detail names only the family, ``BASH_FUNC_*``, because it also reaches
    the log and the approval card. Here the user reads it in their own terminal and has
    to find what set it, so each function is named -- when its name is a plain shell
    identifier, since the environment chose it and it is printed as is. ``which`` also
    gets its usual source: the stock ``/etc/profile.d/which2.sh`` exports it into every
    login shell on RHEL-family systems, with nothing done by the user.
    """

    from kiro_crew import name_grant

    prefix = name_grant._BASH_FUNC_KEY_PREFIX
    stems = (
        key.removeprefix(prefix).removesuffix("%%").removesuffix("()")
        for key in cli_doctor.os.environ
        if key.startswith(prefix)
    )
    names = sorted(name for name in stems if name.isascii() and name.isidentifier())
    if not names:
        return ""
    note = f" Exported shell functions: {', '.join(names)}."
    if "which" in names:
        note += (
            " On RHEL-family systems such as Rocky Linux 9 and Amazon Linux 2023, the stock "
            "/etc/profile.d/which2.sh exports `which` into every login shell; run "
            "`unset -f which` in the shell you start Kiro Crew from."
        )
    return note


#: Where an operator can actually READ the packaged blocked-commands doc.
#: Deliberately a GitHub URL rather than a dashboard page or a repo-relative
#: path: the dashboard has no Docs surface (packaged docs are reached as GitHub
#: links, the base `TipCard` uses), and `src/kiro_crew/...` does not exist on a
#: host that installed the wheel. A pointer an operator cannot follow costs more
#: trust than no pointer, and this line prints on every run where ~/.aws exists.
_BLOCKED_COMMANDS_DOC_URL = (
    "https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/blocked-commands.md"
)


def _doctor_credentials(issues: list[str]) -> None:
    """Report the AWS / credential posture the agent will actually see.

    Exists because "my agent cannot reach AWS" had no self-service answer: the
    credential-file rule lets the agent run AWS CLI calls but not read the files,
    so a refused read looks identical to having no credentials at all, and nothing
    on either side of that told the operator which one they had.

    Advisory only, like the pod-session-bus and memory-pressure probes: ``issues``
    is doctor's exit-code channel, and an unconfigured AWS profile is not a Kiro
    Crew fault. Reporting it is right; failing on it would make ``doctor`` red on
    every host that simply does not use AWS.

    No secret value is read or printed, and nothing under ``~/.aws`` is OPENED:
    the two files are probed for existence, and the profile set and refresh
    posture come from ``aws configure``, the sanctioned path the guidance itself
    names. A diagnostic that parsed the fenced file would be the "different
    reader" this feature talks the agent out of looking for.
    """
    del issues  # advisory-only diagnostic; keeps the call-site signature uniform
    print("\nCredentials")
    aws_dir = Path.home() / ".aws"
    # A sandbox tier that hides ``~/.aws`` refuses the ``stat``, see ``_probe_file``.
    has_config, config_refused = render._probe_file(aws_dir / "config")
    has_creds, creds_refused = render._probe_file(aws_dir / "credentials")
    # A file that answered decides the section; a refusal alone leaves the setup unknown.
    refused = None if has_config or has_creds else config_refused or creds_refused
    if refused is not None:
        print(
            f"  aws:         ⚠️  could not check ~/.aws "
            f"({refused.strerror or type(refused).__name__})"
        )
        render._print_wrapped(
            "If this shell runs inside an agent sandbox, the sandbox can hide ~/.aws: run "
            "`kirocrew doctor` from your own terminal to see the AWS setup. Otherwise check "
            "the ownership and permissions of ~/.aws."
        )
    elif not has_config and not has_creds:
        print("  aws:         ⏹ no ~/.aws config")
        render._print_wrapped(
            "Once you configure one, the SDK resolves credentials itself, so the agent "
            "never needs to read the files. If you use AWS, run `aws configure sso`, "
            "`aws login` (for a project of the new AWS experience) or `aws configure` "
            "in your own terminal."
        )
    else:
        # Resolved once and shared by the "could not ask" branches below: the
        # verdicts cannot change between them, and a second probe would only risk
        # the two lines disagreeing with each other.
        #
        # "Could not ask" has exactly four causes, and each needs its own
        # sentence, because every one of them makes a DIFFERENT statement true:
        # no CLI on the host, a CLI the path checks refuse, a CLI on PATH that
        # lives outside the trusted directories altogether (the per-user
        # Windows install), and a CLI that resolved and then would not
        # run. Collapsing any of them onto "install the AWS CLI" tells an
        # operator who has one to install it -- the same confident wrong answer
        # this section was opened to remove.
        declined_cli = cli_doctor.platform_compat.aws_bin_declined_on_ownership()
        resolved_cli = cli_doctor.platform_compat.trusted_aws_bin()
        outside_cli = (
            None
            if declined_cli or resolved_cli
            else cli_doctor.platform_compat.tool_outside_trusted_dirs("aws")
        )
        profiles = cli_doctor._aws_profile_names()
        if profiles:
            shown = ", ".join(render._safe_display(name) for name in profiles[:6])
            extra = f" (+{len(profiles) - 6} more)" if len(profiles) > 6 else ""
            print(f"  profiles:    ✅ {shown}{extra}")
        elif profiles is None:
            # No aws CLI to ask, and the config file is not ours to read — so the
            # honest report is that the files exist and the profile set is unknown.
            # Which of the four causes it was decides the sentence; see the note
            # where `declined_cli`, `resolved_cli` and `outside_cli` are resolved.
            if declined_cli:
                print(
                    f"  profiles:    ℹ️  ~/.aws present; {render._safe_display(declined_cli)} is not a trusted local copy, so it is not asked"
                )
            elif resolved_cli and cli_doctor._aws_cli_is_v1():
                # AWS CLI v1 has no `configure list-profiles` and refuses it on
                # every call, so "did not answer" would read like a passing hiccup.
                print(
                    f"  profiles:    ⚠️  ~/.aws present; {render._safe_display(resolved_cli)} is AWS CLI v1, which cannot list profiles"
                )
                render._print_wrapped(
                    "listing profiles needs AWS CLI v2: install it in place of this copy, and "
                    "make it the first aws on the gateway's PATH."
                )
            elif resolved_cli:
                print(
                    f"  profiles:    ℹ️  ~/.aws present; {render._safe_display(resolved_cli)} did not answer, so the profile set is unknown"
                )
            elif outside_cli:
                # Present on PATH, but outside the trusted system directories
                # (the per-user AWS CLI v2 install on Windows). Not run, by
                # policy -- so the remediation is where to install it, not
                # whether to.
                print(
                    f"  profiles:    ℹ️  ~/.aws present; {render._safe_display(outside_cli)} is outside the trusted system directories, so it is not run"
                )
                render._print_wrapped(
                    "install the AWS CLI system-wide (an elevated, machine-wide install on "
                    "Windows) if you want doctor to list profiles."
                )
            else:
                print("  profiles:    ℹ️  ~/.aws present; install the AWS CLI to list profiles")
        elif has_creds:
            print("  profiles:    ✅ default (from ~/.aws/credentials)")
        else:
            print("  profiles:    ⚠️  ~/.aws present but `aws configure` lists no profile")
        # Reported as a fact about the profile in use, with no mark either way: a
        # credential_process is one way to refresh credentials, not the setup to
        # have, and a profile without one (SSO, a signed-in session) is not a fault.
        refreshes = cli_doctor._aws_auto_refreshes()
        if refreshes:
            print("  refresh:     ℹ  credential_process configured for the profile in use")
        elif refreshes is None:
            # Nothing here establishes whether credentials expire. Printing the ⏹
            # line anyway told operators with a working credential_process that
            # theirs was absent; naming the wrong cause is the same defect.
            if declined_cli:
                print(
                    f"  refresh:     ℹ️  {render._safe_display(declined_cli)} is not a trusted local copy — not asked about credential_process"
                )
            elif resolved_cli:
                print(
                    f"  refresh:     ℹ️  {render._safe_display(resolved_cli)} did not answer — credential_process not established"
                )
            elif outside_cli:
                print(
                    f"  refresh:     ℹ️  {render._safe_display(outside_cli)} is outside the trusted system directories — not asked about credential_process"
                )
            else:
                print("  refresh:     ℹ️  install the AWS CLI to check for credential_process")
        else:
            print("  refresh:     ℹ  no credential_process for the profile in use")
    vendor = cli_doctor._credential_vendor_line()
    if vendor:
        print("  vending MCP: ✅ available")
        render._print_wrapped(vendor)
    print(
        "  note:        ℹ️  agents cannot READ credential files; that rule does not block AWS CLI calls"
    )
    if has_config or has_creds:
        # Only true once something IS configured. On a host with nothing set up the
        # missing setup is the real answer, and steering the operator away from it
        # would contradict the "no ~/.aws config" line printed above.
        render._print_wrapped(
            "So if an agent reports that AWS is unavailable, it most likely hit the "
            "credential-file block rather than a missing setup — see:"
        )
        # Printed OUTSIDE the wrapper on purpose. `_print_wrapped` breaks on width
        # and split this URL across two lines at its hyphen, which an operator
        # cannot copy back out intact — a broken link is barely better than the
        # dead pointer this replaced.
        print(f"    {_BLOCKED_COMMANDS_DOC_URL}")
    elif refused is None:
        render._print_wrapped(
            "With nothing configured, an agent reporting no AWS access is reporting "
            "the truth — configure a profile first, then re-run this check."
        )
    _doctor_kerberos_ccache()


def _doctor_kerberos_ccache() -> None:
    """Say when agent children are left on a Kerberos cache the sandbox hides.

    The Linux sandbox starts each agent child in its own user namespace, where a
    ``KEYRING:`` ticket cache is a different, empty keyring. Without a usable
    ``/tmp/krb5cc_<uid>`` file, every Kerberos-gated MCP server an agent starts
    reports no ticket while ``klist`` in the user's terminal shows one, and
    nothing else says why. Advisory, like the rest of this section: a host that
    does not use Kerberos has the same default cache. Silent off Linux and when
    the cache is not a ``KEYRING:`` one.
    """
    crew_env = cli_doctor.env
    try:
        keyring = crew_env.krb5_keyring_ccache(cli_doctor.os.environ)
        file_cache = None if keyring is None else crew_env.usable_file_ccache()
    except Exception as exc:  # noqa: BLE001 — an advisory row must not end the report
        print(f"  kerberos:    ⚠️  could not check the ticket cache ({type(exc).__name__})")
        return
    if keyring is None:
        return
    if file_cache is not None:
        print(f"  kerberos:    ✅ agents use the file cache {render._safe_display(file_cache)}")
        render._print_wrapped("`klist -c FILE:<that path>` shows whether its ticket is current.")
        return
    print(f"  kerberos:    ⚠️  ticket cache {render._safe_display(keyring)} is not visible")
    render._print_wrapped(
        "to sandboxed agents, so MCP servers they start that need a Kerberos ticket "
        f"report none. If you use Kerberos, {crew_env.KRB5_KEYRING_REMEDY}."
    )
