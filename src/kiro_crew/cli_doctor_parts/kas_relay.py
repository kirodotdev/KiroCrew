"""The KAS relay rows of ``kirocrew doctor``, shown when KAS is the selected backend.

:func:`_doctor_kas` reports Kiro Crew's own engine, the only one KAS runs
(``acp/kas_route.py``): :func:`_report_kas_bundle` reports the installed
engine -- its version against the release pin, the ``install.json`` entry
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
    from kiro_crew.cli_doctor import kas_relay_help


def _kas_relay_help(binary: str) -> str | None:
    """``acp --help`` text for this kiro-cli, or ``None`` when the probe FAILED.

    The probe is :func:`kiro_cli.kas_relay_help` and the reading is
    :func:`agent_sdk.kas_engine_gap`, both shared with the runtime floor
    (``agent_sdk.kas_engine_unsupported_reason``), so the doctor and the gate
    cannot read the help text differently.
    """
    return kas_relay_help(binary)


def _doctor_kas(issues: list[str]) -> None:
    """Report KAS backend readiness, but only when a role selects KAS.

    KAS is the default harness (an absent or ``""`` ``agent.acp_backend``). Any
    configured role selecting it is enough (``agent_sdk.kas_bundle.kas_selected_for_a_role``:
    main, crewmate, a Bot's pin, an enabled failover member), the same read as
    the Connectivity row: a Claude main beside a KAS Bot needs the engine that
    Bot runs. When no role selects it this is silent, so a Claude Code install
    sees no KAS noise. A stored Kiro CLI pick the loader moved onto KAS loads as
    KAS here too.
    """
    from kiro_crew.agent_sdk import kas_bundle as _kas_bundle

    if _kas_bundle.kas_selected_for_a_role():
        _report_kas_backend(issues)


def _report_kas_bundle(issues: list[str]) -> None:
    """Crew's own installed engine, no kiro-cli row at all.

    KAS never runs kiro-cli, so a missing kiro-cli is not a problem here,
    and reporting one would send the operator to install a binary nothing will
    use. Crew is the auth owner, so the vault row is
    the only credential row -- unless ``agent.kas_api_key_sign_in`` hands the
    engine ``KIRO_API_KEY`` (``auth.bridge.api_key_sign_in_applies``), which the
    owner row then names instead, saying whether a stored sign-in is kept unused
    (``agent.kas_api_key_first``) or absent.
    """
    from kiro_crew.agent_sdk import backend_install, kas_bundle
    from kiro_crew.agent_sdk.host_auth import (
        for_terminal,
        kas_config_unread_note,
        kas_key_waits_note,
    )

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
        # the remedy: only where `_engine_installable_here` says no (an engine
        # build this host cannot run, or a version override in place of the
        # release's pin).
        will_not_install = not backend_install._engine_installable_here()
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
    if edits := kas_bundle.engine_edits_line(installed):
        print(f"  edits:       {edits}")
    try:
        from kiro_crew.auth.bridge import (
            api_key_off_for_unread_config,
            api_key_sign_in_applies,
            api_key_waits_on_sign_out,
            describe_vault_identity,
            vault_holds_identity,
        )

        key_signs_in = api_key_sign_in_applies(os.environ)
        key_waits = api_key_waits_on_sign_out(os.environ)
        config_unread = api_key_off_for_unread_config(os.environ)
        signed_in = vault_holds_identity()
        identity_line = describe_vault_identity()
    except Exception:
        key_signs_in = False
        key_waits = False
        config_unread = False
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
        # The spawn row above is the base argv; this launch also carries the preload.
        print(
            f"  preload:     --require {kas_bundle.key_preload_path()} (added after the node binary)"
        )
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
    key_note = kas_key_waits_note(quoted=True) if key_waits else ""
    if config_unread:
        key_note = kas_config_unread_note(quoted=True)
    if key_note:
        print(f"               {key_note}")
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
    predicate: the installed engine must pass the pin's
    ``engine_spec_permissions_supported``; an installed kiro-cli is not a reader.
    *version* is the installed
    engine's, or ``None`` for no engine: the writer then reads the release's
    pinned engine, the one the first KAS spawn installs, so the row reports that
    version's verdict and says it is the pin, not an installed engine. Neither
    case adds a second issue: the bundle row already names the one fix, the way
    the relay route's missing-kiro-cli row stands alone.
    """
    from kiro_crew.agent_sdk import kas_bundle

    if version is None:
        pinned = kas_bundle.pinned_version()
        if kas_bundle.engine_spec_permissions_supported(pinned):
            print(
                "  auto-approve: ✅ spec `permissions` block written"
                f" (no engine installed yet; the pinned engine KAS {pinned} reads it)"
            )
        else:
            print(
                "  auto-approve: ⚠  spec `permissions` block withheld: no engine installed,"
                f" and the pinned engine KAS {pinned} does not accept it"
            )
        return
    if kas_bundle.engine_spec_permissions_supported(version):
        print(
            "  auto-approve: ✅ spec `permissions` block written"
            f" (the bundled engine KAS {version} reads it)"
        )
        return
    floor = ".".join(str(part) for part in kas_bundle.KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION)
    print(f"  auto-approve: ❌ withheld: the bundled engine KAS {version} is below {floor},")
    print("               the lowest engine verified to accept the field. Fix: run the")
    print(f"               pinned engine ({kas_bundle.host_pin_version()}; unset")
    print(f"               {kas_bundle.KAS_VERSION_OVERRIDE_ENV} or install it).")
    issues.append("the bundled KAS engine is too old to carry the KAS `permissions` block")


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
    """Print the KAS diagnostic block: Kiro Crew's own engine.

    Split from :func:`_doctor_kas` so the backend-selection check there stays a
    positive ``== ACP_BACKEND_KAS`` rather than an early-return on inequality.
    Every KAS spawn runs Crew's own engine (``acp/kas_route.py``), never kiro-cli.
    """
    print("\nKAS backend")
    from kiro_crew.agent_sdk import kas_bundle

    route = kas_bundle.kas_route()
    print(f"  route:       {route.name} -- {route.describe()}")
    _report_kas_bundle(issues)
