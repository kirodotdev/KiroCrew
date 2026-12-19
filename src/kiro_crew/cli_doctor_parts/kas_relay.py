"""The KAS relay rows of ``kirocrew doctor``, shown when KAS is the selected backend.

:func:`_doctor_kas` reports whether the installed kiro-cli's ``acp`` relay can serve the
KAS engine: the bundle, the relay's help text, the spec permissions it needs and the
builtin tool vocabulary it was measured against. On the bundle route
(``agent.kas_bundle`` on) :func:`_report_kas_bundle` reports Crew's own installed
engine instead -- its version against the release pin, the ``install.json`` entry
points, the spawn argv and the auth owner (the vault, or ``KIRO_API_KEY`` under
``agent.kas_api_key_sign_in``) -- and asks nothing of
kiro-cli. The ACP names these rows read stay imported by ``kiro_crew.cli_doctor``, so
this module imports no ``kiro_crew.acp`` module. New KAS rows go here.

Composed onto ``kiro_crew.cli_doctor``, the command's one import path and patch target;
see :mod:`kiro_crew.cli_doctor_parts`.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.cli_doctor import (
        ACP_BACKEND_KAS,
        KAS_RELAY_ENGINE,
        KIRO_CLI_BIN,
        PATH_ONLY_INSTALL_NOTE,
        SPEC_PERMISSIONS_MIN_VERSION,
        KiroCrewConfig,
        build_kas_argv,
        installed_kiro_cli_version,
        kas_auth_client_flag_supported,
        kas_engine_gap,
        kas_relay_help,
        kas_verified_releases,
        kas_vocabulary_drift,
        kiro_cli_installed,
        resolve_kiro_cli,
        spec_permissions_supported,
    )


def _kas_relay_help(binary: str) -> str | None:
    """``acp --help`` text for this kiro-cli, or ``None`` when the probe FAILED.

    The probe is :func:`kiro_cli.kas_relay_help` and the reading is
    :func:`agent_sdk.kas_engine_gap`, both shared with the runtime floor
    (``agent_sdk.kas_engine_unsupported_reason``), so the doctor and the gate
    cannot read the help text differently.
    """
    return kas_relay_help(binary)


def _doctor_kas(issues: list[str]) -> None:
    """Report KAS backend readiness, but only when KAS is the selected backend.

    KAS is the default harness (an absent or ``""`` ``agent.acp_backend``);
    when another harness is selected this is silent so a kiro-cli / Claude Code
    install sees no KAS noise. When it IS
    selected, KAS is served by kiro-cli's own ACP relay (see
    :mod:`kiro_crew.acp.kas_transport`), so the thing that makes a selected KAS
    backend fail at session-create time is a kiro-cli whose ``acp`` subcommand
    cannot select the KAS engine. The only credential read here is Crew's own
    vault -- the same read the runtime makes to pick the spawn's auth owner:
    the relay resolves tokens from the vault when it holds a usable identity
    and from kiro-cli's own store otherwise, and the sign-in rows above report
    that same decision.
    """
    # Positive backend test (not ``!= ACP_BACKEND_KAS``): an inequality would
    # silently capture every harness added later — see the harness-parity gate.
    # A stored Kiro CLI pick runs on KAS wherever kiro-cli offers v3, so the same
    # relay and engine rows answer whether it does here. Not on the bundle route,
    # where the pick stays on kiro-cli.
    agent = KiroCrewConfig.load().agent
    if agent.acp_backend == ACP_BACKEND_KAS or (_kiro_cli_selected() and not agent.kas_bundle):
        _report_kas_backend(issues)


def _kiro_cli_selected() -> bool:
    """Whether ``agent.acp_backend`` is stored as the Kiro CLI pick (``"kiro"``).

    The loaded field already reads KAS for that pick, so the stored value is what
    tells the engine row to offer the kiro-cli upgrade instead of a harness switch
    the user has already made. An unreadable document reads as no pick.
    """
    try:
        from kiro_crew.config.loader_document import acp_backend_stored_as_kiro

        return acp_backend_stored_as_kiro()
    except Exception:
        return False


def _kiro_pick_verdict() -> tuple[bool | None, str | None, bool]:
    """The gateway floor's ``(offers_kas, reason, refused)`` for a stored Kiro CLI pick.

    The gateway promotes the pick only when ``agent_sdk.kas_engine_verdict`` and
    then ``agent_sdk.kas_engine_start_verdict`` both answer ``True``; every unknown
    (no trusted kiro-cli, a failed or sandbox-refused spawn, a start that did not
    finish), every gap and a v3 start kiro-cli refused keep it on v2. The doctor
    reads those verdicts rather than its own probe, so its rows cannot claim KAS
    where the floor's probes could not run. *refused* is whether the gap is that
    refused start rather than help without v3. An exception reads as unknown.
    """
    try:
        from kiro_crew.agent_sdk import kas_engine_start_verdict, kas_engine_verdict

        offers_kas, reason = kas_engine_verdict()
        if offers_kas is not True:
            return offers_kas, reason, False
        starts, refusal = kas_engine_start_verdict()
        return starts, refusal, starts is False
    except Exception:  # noqa: BLE001 - an unanswerable probe keeps the pick on v2
        return None, None, False


def _kas_selectable() -> bool:
    """Whether KAS is selectable here; the floor moves a Kiro CLI pick onto it only then."""
    try:
        from kiro_crew.acp_backends import selectable_backends

        return ACP_BACKEND_KAS in selectable_backends()
    except Exception:  # noqa: BLE001 - an unreadable registry reads as not selectable
        return False


def _report_kas_bundle(issues: list[str], *, automatic: bool = False) -> None:
    """The bundle route: Crew's own installed engine, no kiro-cli row at all.

    *automatic* is whether the route was chosen because kiro-cli's relay cannot
    run here; the missing-engine row then names no ``agent.kas_bundle`` switch.

    The route never runs kiro-cli, so a missing kiro-cli is not a problem here,
    and reporting one would send the operator to install a binary nothing will
    use. The one place an installed kiro-cli still matters is the auto-approve
    row: it reads the same spec files. Crew is the auth owner, so the vault row is
    the only credential row -- unless ``agent.kas_api_key_sign_in`` hands the
    engine ``KIRO_API_KEY`` (``auth.bridge.api_key_sign_in_applies``), which the
    owner row then names instead, saying whether a stored sign-in is kept unused
    (``agent.kas_api_key_first``) or absent.
    """
    from kiro_crew.agent_sdk import backend_install, kas_bundle
    from kiro_crew.agent_sdk.host_auth import for_terminal, kas_key_waits_note

    installed = kas_bundle.installed_bundle()  # type: ignore[misc]  # checked before kas_bundle
    if installed is None:
        # A host the engine cannot run on (glibc below the floor, no build for its
        # architecture) is refused by every install, so neither the first chat nor
        # `kirocrew kas install` is a remedy there; the row names the cause the
        # install would refuse with.
        try:
            kas_bundle.require_loadable_host()
        except kas_bundle.KasHostUnsupported as exc:
            print(f"  bundle:      ❌ {exc}")
            issues.append(f"Kiro Crew's KAS engine cannot run on this host: {exc}")
            return
        # A failure, by the engine guarantee: the gateway installs the pinned
        # engine when it starts, so a missing one means that install failed.
        # Another version on disk is not "nothing installed": name what is there
        # and what this release needs, which is what a release whose pin moved
        # leaves behind when its engine refresh did not finish.
        needed = kas_bundle.pinned_version()  # type: ignore[misc]
        try:
            on_disk = kas_bundle.installed_versions()  # type: ignore[misc]
        except OSError as exc:
            # An engines directory the doctor cannot list is its own finding: the
            # first chat's install cannot write there either. The rest of the
            # report still runs.
            print(f"  bundle:      ❌ cannot read {kas_bundle.kas_engines_root()}: {exc}")  # type: ignore[misc]
            print("               Fix: restore read access to it, then: kirocrew kas install")
            issues.append(f"the KAS engine directory cannot be read: {exc}")
            _report_kas_bundle_spec_permissions(None, issues)
            return
        # Whether the rows say the gateway will not install the pin, which decides
        # the remedy: only on the automatic route, and only where
        # `_engine_installable_here` says no (an engine build this host cannot
        # run, or a version override in place of the release's pin).
        will_not_install = automatic and not backend_install._engine_installable_here()
        if needed in on_disk:
            # A directory at the pin's name that does not read back as an engine:
            # an install refuses to overwrite it, so only --force replaces it.
            print(f"  bundle:      ❌ KAS {needed} is on disk but incomplete")
            print("               Fix: kirocrew kas install --force")
            issues.append(f"the KAS engine directory for {needed} is incomplete")
        elif on_disk:
            print(
                f"  bundle:      ❌ KAS {', '.join(on_disk)} installed, but this release "
                f"needs KAS {needed}"
            )
            # Engine guarantee: a missing engine is always an issue.
            issues.append(
                f"Kiro Crew's KAS engine {needed} is not installed and the gateway will "
                f"not install it on this host; on disk: {', '.join(on_disk)}"
                if will_not_install
                else f"the KAS engine this release needs ({needed}) is not installed; "
                f"on disk: {', '.join(on_disk)}"
            )
        else:
            print(f"  bundle:      ❌ not installed under {kas_bundle.kas_engines_root()}")  # type: ignore[misc]
            issues.append(
                "Kiro Crew's KAS engine is not installed and the gateway will not "
                "install it on this host"
                if will_not_install
                else "the KAS engine this release needs is not installed"
            )
        if needed not in on_disk:
            if will_not_install:
                print("               The gateway will not install it on this host. To try now:")
            else:
                print("               The gateway installs it when it starts. To do it now:")
            print("               kirocrew kas install")
        _report_kas_bundle_spec_permissions(None, issues)
        return
    if installed.packaged:
        where = " (built into the wheel)"
    elif installed.bundled:
        where = " (built into the app)"
    else:
        where = ""
    print(f"  bundle:      ✅ KAS {installed.version}, Node {installed.node_version or '?'}{where}")
    _report_kas_bundle_pin(installed.version)
    # The two entry points ``install.json`` records, each on its own row: the
    # spawn row below joins them into one argv, which is the right thing to copy
    # into a terminal and the wrong thing to read a path out of.
    print(f"  install.json: {installed.root / kas_bundle.KAS_BUNDLE_INSTALL_RECORD_NAME}")
    print(f"  engine:      {installed.acp_server}")
    print(f"  node:        {installed.node_bin}")
    print(f"  spawn:       {' '.join(kas_bundle.bundle_spawn_argv(installed))}")
    try:
        from kiro_crew.auth.bridge import (
            api_key_sign_in_applies,
            api_key_waits_on_sign_out,
            describe_vault_identity,
            vault_holds_identity,
        )

        key_signs_in = api_key_sign_in_applies(os.environ)
        key_waits = api_key_waits_on_sign_out(os.environ)
        signed_in = vault_holds_identity()
        identity_line = describe_vault_identity()
    except Exception:
        key_signs_in = False
        key_waits = False
        signed_in = False
        identity_line = None
    if key_signs_in:
        # The key also applies over a stored sign-in when agent.kas_api_key_first
        # puts it first, so the row says which of the two cases this is.
        if signed_in:
            print(
                "  auth owner:  KIRO_API_KEY (agent.kas_api_key_first; the stored Kiro Crew"
                " sign-in is kept but unused)"
            )
        else:
            print("  auth owner:  KIRO_API_KEY (agent.kas_api_key_sign_in; no Kiro Crew sign-in)")
        _report_kas_bundle_spec_permissions(installed.version, issues)
        return
    print("  auth owner:  Kiro Crew vault (the only owner on this route)")
    # Ownership and health are separate facts: vault_holds_identity reads only
    # the token; the describe verdict is the only read that sees issuer rejection.
    healthy = identity_line is not None and identity_line.endswith("-> usable")
    from kiro_crew.doctor_checks import confinement, render

    hidden = confinement._crew_vault_hidden() if signed_in and not healthy else None
    if hidden:
        # As on the relay route: from this shell the vault says nothing about the
        # sign-in, so no verdict, no remedy and no sign-out note.
        render._print_confined_skip("crew vault", hidden)
        _report_kas_bundle_spec_permissions(installed.version, issues)
        return
    key_waits_note = kas_key_waits_note(quoted=True) if key_waits else ""
    if key_waits_note:
        print(f"               {key_waits_note}")
    if identity_line:
        print(f"  crew vault:  {identity_line}")
    if signed_in and healthy:
        print("  crew vault:  ✅ signed in through Kiro Crew")
    elif signed_in:
        print(
            "  crew vault:  ⚠️  signed in through Kiro Crew, but the sign-in may not be usable;"
            " see the line above"
        )
        print(f"               {for_terminal(kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY)}")
    else:
        print("  crew vault:  ⚠️  not signed in; the first prompt will ask for a sign-in")
        print(f"               {for_terminal(kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY)}")
    _report_kas_bundle_spec_permissions(installed.version, issues)


def _report_kas_bundle_spec_permissions(version: str | None, issues: list[str]) -> None:
    """Whether the spec ``permissions`` block is written on the bundle route.

    The bundle route's spelling of :func:`_report_kas_spec_permissions`, reporting
    the writer's rule (``auto_approve._spec_permissions_accepted``) from the same
    predicates: the installed engine must pass the pin's
    ``engine_spec_permissions_supported``, and an installed kiro-cli must also pass
    its own gate, since it reads the same files. *version* is the installed
    engine's, or ``None`` for no engine: an unknown version, which the gate reads
    as withheld, so the row says so instead of staying silent -- without a second
    issue, since the bundle row already names the one fix, the way the relay
    route's missing-kiro-cli row stands alone.
    """
    from kiro_crew.agent_sdk import kas_bundle

    if kas_bundle.engine_spec_permissions_supported(version):
        if _report_bundle_kiro_cli_refusal(issues):
            return
        print(
            "  auto-approve: ✅ spec `permissions` block written"
            f" (the bundled engine KAS {version} reads it)"
        )
        return
    floor = ".".join(str(part) for part in kas_bundle.KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION)
    if version is None:
        print("  auto-approve: ⚠  spec `permissions` block withheld: no engine bundle installed")
        print("               It is written once `kirocrew kas install` lays the engine down.")
        return
    print(f"  auto-approve: ❌ withheld: the bundled engine KAS {version} is below {floor},")
    print("               the lowest engine verified to accept the field. Fix: run the")
    print(f"               pinned engine ({kas_bundle.host_pin_version()}; unset")
    print(f"               {kas_bundle.KAS_VERSION_OVERRIDE_ENV} or install it).")
    issues.append("the bundled KAS engine is too old to carry the KAS `permissions` block")


def _report_bundle_kiro_cli_refusal(issues: list[str]) -> bool:
    """Print the withheld row when an installed kiro-cli refuses the block; say if it did.

    No kiro-cli installed prints nothing: the engine alone decides. Whether one
    is installed is ``kiro_cli.kiro_cli_installed``, the writer's own predicate,
    so the two cannot disagree.
    """
    if not kiro_cli_installed():
        return False
    cli_version = installed_kiro_cli_version()
    if spec_permissions_supported(cli_version):
        return False
    floor = ".".join(str(part) for part in SPEC_PERMISSIONS_MIN_VERSION)
    shown = "unknown" if cli_version is None else ".".join(str(p) for p in cli_version)
    print(f"  auto-approve: ❌ withheld: kiro-cli ({shown}) is installed and reads the")
    print("               same specs, and it may refuse the field. Fix: update kiro-cli")
    print(f"               to {floor} or newer, or uninstall it.")
    if cli_version is None:
        print(f"               ({PATH_ONLY_INSTALL_NOTE}).")
    issues.append("kiro-cli is installed but cannot carry the KAS `permissions` block")
    return True


def _report_kas_bundle_pin(installed_version: str) -> None:
    """The installed engine against this release's pin.

    ``installed_bundle()`` looks up exactly the version ``pinned_version()`` names,
    so the installed version can differ from this host's pin only through the
    ``KIROCREW_KAS_VERSION`` override; that is the one case worth a ⚠️, because it
    is the gateway's environment choosing an engine this release was not tested
    with, and the row names the variable so the operator can find it. Every other
    installed version (an older release's engine, kept so a rollback finds its
    own) is listed, not judged.
    """
    from kiro_crew.agent_sdk import kas_bundle

    pin = kas_bundle.host_pin_version()
    if installed_version == pin:
        print(f"  pin:         ✅ KAS {pin} is this release's pin")
    else:
        print(f"  pin:         ⚠️  running KAS {installed_version}; this release pins {pin}")
        print(
            f"               ({kas_bundle.KAS_VERSION_OVERRIDE_ENV} is set in the gateway's"
            " environment; unset it to run the pin)"
        )
    try:
        versions = kas_bundle.installed_versions()  # type: ignore[misc]  # PEP 562 re-export
        others = [v for v in versions if v != installed_version]
    except Exception:
        others = []
    if others:
        print(f"  also installed: {', '.join(others)} (kept for rollback; `kirocrew kas remove`)")


def _report_kas_backend(issues: list[str]) -> None:
    """Print the KAS diagnostic block (relay binary + engine support).

    Split from :func:`_doctor_kas` so the backend-selection check there stays a
    positive ``== ACP_BACKEND_KAS`` rather than an early-return on inequality.
    """
    print("\nKAS backend")
    from kiro_crew.agent_sdk import kas_bundle

    route = kas_bundle.kas_route()
    # The route first, and why: the bundle route can be chosen automatically when
    # kiro-cli's relay cannot run, and that switch must be visible here.
    print(f"  route:       {route.name} -- {route.describe()}")
    if route.bundle:
        _report_kas_bundle(issues, automatic=route.automatic)
        return
    binary = resolve_kiro_cli()
    if not binary:
        print(f"  relay:       ❌ {KIRO_CLI_BIN} not found")
        print("               Fix: install kiro-cli; it serves KAS over its acp relay.")
        issues.append("KAS backend selected but kiro-cli is not installed")
        return

    # Same decision the runtime makes at spawn: Crew owns auth when its own
    # vault holds an identity, kiro-cli otherwise. Reported so the operator sees
    # which credential the next KAS process will actually draw on. Deferred
    # import: this module is on the dashboard's boot path and kiro_crew.auth
    # brings the cryptography wheel with it (see kas_host_auth's module doc).
    # An import or probe failure leaves the diagnostic on the kiro-cli path
    # rather than ending the whole doctor report.
    try:
        from kiro_crew.auth.bridge import describe_vault_identity, vault_holds_identity

        host_auth = vault_holds_identity()
        identity_line = describe_vault_identity()
    except Exception:
        host_auth = False
        identity_line = None

    # The release gate the runtime applies to a Crew-owned spawn's flag.
    client_flag = host_auth and kas_auth_client_flag_supported(installed_kiro_cli_version())
    relay_argv = build_kas_argv(binary, host_auth=host_auth, client_flag=client_flag)
    print(f"  relay:       ✅ {' '.join(relay_argv)}")
    print(
        "  auth owner:  "
        + (
            "Kiro Crew vault (signed in through Kiro Crew)"
            if host_auth
            else "kiro-cli credential store (--auth-method cli)"
        )
    )
    # The fields the owner decision reads, so a vault that will fail its first
    # callback (expired, nothing to renew it) is visible here rather than as a
    # broken spawn. Printed whenever something is stored, including the case the
    # probe rejected -- that is exactly the one worth seeing.
    from kiro_crew.doctor_checks import confinement, render

    unusable = host_auth and not (identity_line or "").endswith("-> usable")
    hidden = confinement._crew_vault_hidden() if unusable else None
    if hidden:
        # The sandbox hides the vault from this shell, so its verdict and remedy
        # would be about the sandbox, not the sign-in.
        render._print_confined_skip("crew vault", hidden)
    else:
        if identity_line:
            print(f"  crew vault:  {identity_line}")
        if unusable:
            # A stored vault entry is the sign-in even when it cannot be used: the
            # spawn never falls back to kiro-cli's, so say how to get out of it.
            print(
                "               Sign in again with `kirocrew kas login --provider idc ...`, or"
                " remove it with `kirocrew kas logout` to use kiro-cli's sign-in."
            )
    # Before the help probe, not after: the row reads ``--version``, which is a
    # different spawn from ``acp --help``, so a failed help probe establishes
    # nothing about it. The early ``return`` below is for the ENGINE rows alone;
    # letting it swallow this row would hide a withheld auto-approve on exactly
    # the host where kiro-cli is misbehaving. Both rows matter only to KAS
    # sessions, so a Kiro CLI pick the gateway keeps on v2 skips them.
    pick = _kiro_cli_selected()
    refused = False
    if pick:
        offers_kas, gap, refused = _kiro_pick_verdict()
        known = offers_kas is not None
    else:
        offers_kas = None
        help_text = _kas_relay_help(binary)
        known = help_text is not None
        gap = kas_engine_gap(help_text) if help_text is not None else None
    if not pick or (offers_kas is True and _kas_selectable()):
        _report_kas_spec_permissions(issues)
        _report_kas_tool_vocabulary(issues)
    if not known:
        # The probe itself failed, so nothing is known either way. Advisory: a
        # diagnostic must not invent a verdict it could not establish. A pick's
        # verdict is also unknown when its help ran and the v3 start did not finish.
        print(
            (
                "  engine:      ⚠️  could not check kiro-cli's v3 engine; engine support"
                " unknown; your Kiro CLI selection stays on kiro-cli's v2 engine"
                if pick
                else "  engine:      ⚠️  could not read `acp --help`; engine support unknown"
            )
        )
        return
    # The same reading the gateway's boot floor acts on: a gap is definite.
    if gap is None and not pick:
        # The help lists v3 even where kiro-cli then refuses to run it, which KAS
        # sessions hit at their start, so one start of the engine tells them apart.
        # A pick already read the floor's own start verdict above.
        from kiro_crew.agent_sdk import kas_engine_start_verdict

        _starts, refusal = kas_engine_start_verdict(binary)
        if refusal:
            gap, refused = refusal, True
    if gap is None and pick and not _kas_selectable():
        # The floor moves a pick onto KAS only while KAS is selectable here.
        print(
            f"  engine:      ⚠️  {KAS_RELAY_ENGINE} supported, but KAS is not available here;"
            " your Kiro CLI selection stays on kiro-cli's v2 engine"
        )
    elif gap is None and pick:
        print(
            f"  engine:      ✅ {KAS_RELAY_ENGINE} supported; your Kiro CLI selection runs on KAS"
        )
    elif gap is None:
        print(f"  engine:      ✅ {KAS_RELAY_ENGINE} supported")
    elif pick:
        # A Kiro CLI pick runs on KAS only where kiro-cli offers v3; here the gateway
        # keeps it on kiro-cli's v2 engine, which kiro-cli is retiring.
        print(f"  engine:      ❌ {gap}; your Kiro CLI selection stays on kiro-cli's v2 engine")
        from kiro_crew.agent_sdk.kiro_cli_release import kiro_cli_update_step

        # The step names this binary, absolute so it runs from any folder: a bare
        # ``kiro-cli`` in a shell can be another copy.
        first, *rest = kiro_cli_update_step(os.path.abspath(binary), os.environ).splitlines()
        print(f"               Fix: {first}")
        for line in rest:
            print(f"               {line}")
        issues.append(
            f"kiro-cli cannot run its v3 (KAS) engine: {gap}"
            if refused
            else f"kiro-cli is too old for its v3 (KAS) engine: {gap}"
        )
    else:
        print(f"  engine:      ❌ {gap}")
        print("               Fix: update kiro-cli, or switch agent.acp_backend to kiro.")
        issues.append(f"kiro-cli cannot serve the KAS engine: {gap}")
    # Reported from the SAME decision as the ``auth owner:`` line above, so the
    # two cannot disagree: the relay resolves every access token from whichever
    # store owns the spawn -- Crew's vault when it holds a usable identity,
    # kiro-cli's own store otherwise. The detail for each store lives in the
    # sign-in rows and the ``crew vault:`` line rather than being restated here.
    if host_auth:
        print("  token:       ➖ Kiro Crew vault sign-in (see the auth owner line above)")
    else:
        from kiro_crew.agent_sdk import entitlement_label

        print(
            f"  token:       ➖ {entitlement_label(ACP_BACKEND_KAS)} "
            "(see the sign-in rows above)"
        )


def _report_kas_spec_permissions(issues: list[str]) -> None:
    """Whether this kiro-cli can carry the spec ``permissions`` block KAS reads.

    The block is how Crew's auto-approve list reaches KAS's policy engine, and it
    is written only when the installed kiro-cli accepts the field: that binary
    validates specs with serde ``deny_unknown_fields``, so a release predating the
    field refuses the WHOLE spec and drops every Crew MCP server from the session.
    Withholding it is the smaller loss, but it IS a loss, and this is the only
    place it is visible. Reported inside the KAS block rather than
    beside the model rows because it costs nothing until KAS is the selected
    backend -- which is exactly when this block prints.
    """
    version = installed_kiro_cli_version()
    if spec_permissions_supported(version):
        print("  auto-approve: ✅ spec `permissions` block written (KAS reads it)")
        return
    floor = ".".join(str(part) for part in SPEC_PERMISSIONS_MIN_VERSION)
    if version is None:
        # Not "too old": the version could not be read at all, most often because
        # kiro-cli resolves only through PATH and the probe spawns pinned paths
        # only. The writer withholds a NEW block here but keeps one already on
        # disk, so the remedy is to make the binary probeable, not to update it.
        print("  auto-approve: ⚠️  spec `permissions` block not seeded: kiro-cli version unknown")
        print(f"               ({PATH_ONLY_INSTALL_NOTE}). A block already on disk is kept.")
        issues.append("kiro-cli version unknown, so the KAS `permissions` block is not seeded")
        return
    shown = ".".join(str(part) for part in version)
    print(f"  auto-approve: ❌ withheld: this kiro-cli ({shown}) refuses the field")
    print("               It validates specs with deny_unknown_fields, so writing `permissions`")
    print("               would make the whole spec unreadable and drop every Kiro Crew MCP")
    print(f"               server. Fix: update kiro-cli to {floor} or newer. If the spec")
    print("               already carries the block, `kirocrew setup --agent-only --clean`")
    print("               rebuilds it without the key.")
    issues.append("kiro-cli is too old to carry the KAS `permissions` block")


def _report_kas_tool_vocabulary(issues: list[str]) -> None:
    """Whether the installed engine is one the KAS tool-vocabulary tables were read from.

    Crew mounts a spec's kiro-cli tool names on KAS by translating them to KAS's
    built-in ids and governs KAS ids under their kiro-cli names
    (``platform.tool_names``). Both directions were measured on ONE engine
    release; any other kiro-cli ships a different KAS, which may rename a
    built-in, add one, or (older) lack one. The mount direction fails silent
    (an id the engine does not recognise is dropped from the spec's tool set
    without an error, so a read tool is simply absent from the agent), the
    policy direction fails permissive (an id the table does not know is
    governed only under its own name), so a mismatch in either direction is
    worth one line here. Advisory: another release is not known to have
    drifted, only not known not to have.
    """
    version = installed_kiro_cli_version()
    verified = kas_verified_releases()
    drift = kas_vocabulary_drift(version)
    if drift == "unknown" or version is None:
        print(
            f"  tool names:  ➖ vocabulary verified on kiro-cli {verified}; installed version unknown"
        )
        return
    shown = ".".join(str(part) for part in version)
    if not drift:
        print(f"  tool names:  ✅ vocabulary verified on kiro-cli {verified} (installed {shown})")
        return
    if drift == "older":
        # Unverified, not compatible: the tables were read from the verified
        # releases and an older KAS may lack an id or spell it differently. Same
        # standing as a newer one -- only the direction of the drift risk differs.
        print(
            f"  tool names:  ⚠️  installed kiro-cli {shown} is older than every release ({verified})"
        )
        print("               the KAS tool-name tables were verified on; not verified against it.")
        print("               A built-in the tables name may be absent or spelled differently.")
        return
    # A newer kiro-cli is the normal state between re-measurements, so it is
    # informational: there is nothing for the user to do, and the maintainer
    # steps live in the fixture's note, not in user-facing output.
    print(f"  tool names:  ➖ not yet checked against kiro-cli {shown}; checked on {verified}")
    print("               Nothing to do. A built-in tool this kiro-cli renamed would be")
    print("               missing from the agent until a Kiro Crew update learns the name.")
