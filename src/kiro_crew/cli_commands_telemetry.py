"""``kirocrew telemetry``: local metric recording and the anonymous beacon.

``_telemetry`` prints both switches (``status``) or writes both to ``config.json``
(``enable``, ``disable``), then reads the effective config back and says when an overlay
or an environment variable keeps either one from following the write.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import stat
import sys

from kiro_crew import __version__, beacon, platform_compat
from kiro_crew.config.loader import (
    ConfigReadError,
    KiroCrewConfig,
    config_path,
    update_config_locked,
)


def _telemetry(args: argparse.Namespace) -> None:
    """Inspect or toggle usage data: local metric recording and the anonymous beacon.

    ``status`` is read-only and never materializes an install id. ``disable`` /
    ``enable`` persist BOTH switches, ``telemetry.enabled`` (local recording) and
    ``telemetry.beacon_enabled`` (the heartbeat), to config.json, so the choice
    survives restarts and upgrades — an env-var-only opt-out would silently lapse
    the next time the user launched from a different shell.
    """
    action = getattr(args, "telemetry_action", None) or "status"
    cfg = KiroCrewConfig.load()

    if action == "status":
        print(_format_recording_status(cfg))
        print()
        print(
            beacon.format_status(
                beacon.status(
                    cfg.telemetry.beacon_endpoint,
                    enabled=cfg.telemetry.beacon_enabled,
                    app_version=__version__,
                )
            )
        )
        return

    if action not in ("disable", "enable"):
        print(f"❌ Unknown telemetry action: {action}", file=sys.stderr)
        sys.exit(1)

    want = action == "enable"
    # Refuse a re-enable an enterprise ceiling has pinned off, mirroring the
    # dashboard PATCH route's 403. Without this the CLI would write
    # beacon_enabled: true and print "ENABLED" on a host where should_send()
    # blocks every heartbeat — the exact false-promise-on-a-privacy-control this
    # command's overlay check below already exists to prevent. Only the ENABLE
    # direction is gated: writing false is always allowed (tightest-wins).
    # audit_tool: this is an ENFORCEMENT decision (it refuses a write), so it
    # routes through the audited seam and lands a governance_decision SEL record —
    # same disposition as the send gate. A distinct tool name per call site keeps
    # the trail readable about WHICH control refused.
    if want and beacon.is_governance_pinned_off(audit_tool="telemetry_enable_cli"):
        print(
            "❌ The anonymous beacon is pinned OFF by your administrator's "
            "security policy (capabilities.telemetry).",
            file=sys.stderr,
        )
        print(
            "   Not writing config.json — the setting would have no effect.",
            file=sys.stderr,
        )
        sys.exit(1)
    # Turning local recording ON is local-only unless an export destination is
    # configured, in which case it would also start sending metrics off the
    # machine. The dashboard refuses that write with a 409; this command does the
    # same for recording (the heartbeat is still written) and says why. An
    # unresolvable posture counts as egress: fail closed.
    set_recording = True
    if want:
        try:
            # The built-in Kiro destination does not count: it needs no
            # written opt-in.
            from kiro_crew.metrics.kiro_export import egress_needs_written_opt_in

            set_recording = not egress_needs_written_opt_in(cfg.telemetry)
        except Exception:  # noqa: BLE001 - unknown posture is treated as egress
            set_recording = False
    path = config_path()

    def _mutate_telemetry(data: dict) -> dict:
        """Apply telemetry toggle inside the config lock."""
        if not isinstance(data, dict):
            # Should not happen (read_config_for_update rejects non-objects),
            # but guard defensively.
            print(
                f"❌ {path} is not a JSON object ({type(data).__name__}); refusing to "
                "overwrite it. Fix or move the file, then retry.",
                file=sys.stderr,
            )
            sys.exit(1)
        # Same rule as the whole-file check above, applied to the section: coercing a
        # non-object section to {} would DISCARD whatever the user had there and then
        # print success. Absent is fine (create it); present-but-wrong-type is a
        # refusal, because this command cannot know what the value was meant to be.
        telemetry = data.get("telemetry")
        if telemetry is None:
            telemetry = {}
        elif not isinstance(telemetry, dict):
            print(
                f'❌ {path} has a non-object "telemetry" value '
                f"({type(telemetry).__name__}); refusing to overwrite it. Fix or "
                "remove it, then retry.",
                file=sys.stderr,
            )
            sys.exit(1)

        if set_recording:
            telemetry["enabled"] = want
        telemetry["beacon_enabled"] = want
        data["telemetry"] = telemetry
        return data

    try:
        update_config_locked(path, mutate=_mutate_telemetry, fsync=True, stamp_meta=False)
        # restrict_to_owner: the atomic write creates a NEW inode, so without
        # this an operator's tightened mode is silently replaced by the umask
        # default.  config.json can hold inline credentials, so a telemetry
        # toggle must never widen who can read it.  The locked helper preserves
        # mode on POSIX; restrict_to_owner applies the owner-only DACL on
        # Windows (and 0600 on POSIX for new files). Fail-loud so a lockdown
        # that cannot be applied surfaces rather than silently leaving the file
        # wide open.
        try:
            mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
        except OSError:
            mode = 0o600
        if not platform_compat.IS_POSIX or mode == 0o600:
            platform_compat.restrict_to_owner(path)
    except ConfigReadError as exc:
        err_str = str(exc)
        if "not a JSON object" in err_str:
            print(
                f"❌ {path} is not a JSON object; refusing to "
                "overwrite it. Fix or move the file, then retry.",
                file=sys.stderr,
            )
        else:
            print(f"❌ Could not read {path}: {exc}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(f"❌ Could not write {path}: {exc}", file=sys.stderr)
        sys.exit(1)

    # Verify the write actually took EFFECT before claiming success.
    # config.local.json deep-merges OVER config.json at load, so a host that
    # sets this key locally would keep sending while this command
    # printed "DISABLED" — a false promise on a privacy control is worse than an
    # error, so re-read the effective config and report the shadowing file.
    exporting = False
    loaded_cfg: object = None
    try:
        loaded_cfg = KiroCrewConfig.load()
        loaded = loaded_cfg.telemetry
        effective = loaded.beacon_enabled
        recording = loaded.enabled
        if want and not set_recording and recording:
            from kiro_crew.metrics.provider import outbound_consented

            # Recording on by default is not an opt-in to export, so a
            # configured destination may still be sending nothing.
            exporting = outbound_consented(loaded_cfg)
    except Exception:  # noqa: BLE001 - diagnostics must not mask the write
        effective = want
        recording = want
    if set_recording and recording != want:
        state = "ON" if recording else "OFF"
        print(
            f"Warning: wrote {path.name}, but local metric recording is still {state}: an "
            "overlay in config.local.json takes precedence.",
            file=sys.stderr,
        )
        print("   Edit telemetry.enabled there too.", file=sys.stderr)
        sys.exit(1)
    if effective != want:
        state = "ENABLED" if effective else "DISABLED"
        print(
            f"⚠️  Wrote {path.name}, but the beacon is still {state}: an overlay "
            "in config.local.json takes precedence.",
            file=sys.stderr,
        )
        print(
            "   Edit telemetry.beacon_enabled there too, or export "
            f"{beacon.DISABLE_ENV}=1 to override everything.",
            file=sys.stderr,
        )
        sys.exit(1)

    if want and not set_recording and recording and exporting:
        # Recording was already on before this command; saying it was "NOT turned
        # on" would tell the user both recording and export are off while both run.
        print("Anonymous usage beacon ENABLED (one heartbeat per day).")
        print(
            "   Local metric recording was already on, and this host is configured to "
            "export metrics off the machine. This command changed neither; the "
            "config file, where the destination is configured, controls both."
        )
    elif want and not set_recording and recording:
        # On by default only: the destination is configured but nothing is sent.
        print("Anonymous usage beacon ENABLED (one heartbeat per day).")
        print(
            "   Local metric recording is on by default. This host has an export "
            "destination configured, but nothing is exported until "
            "telemetry.enabled: true is written in the config file."
        )
        if _kiro_telemetry_listed():
            print("   Product usage metrics are sent to Kiro telemetry (kiro-telemetry).")
    elif want and not set_recording:
        print("Anonymous usage beacon ENABLED (one heartbeat per day).")
        print(
            "   Local metric recording was NOT turned on: this host is configured to "
            "export metrics off the machine, so turning it on would also start that "
            "export. Set telemetry.enabled in the config file instead, where the "
            "destination is configured."
        )
    elif want:
        print("Usage data ENABLED: local metric recording and the anonymous beacon")
        print("   (one heartbeat per day).")
        if _kiro_telemetry_listed():
            print(
                "   Product usage metrics are also sent to Kiro telemetry (kiro-telemetry), "
                "labelled with a hashed install ID.",
                flush=True,
            )
        print("   Run 'kirocrew telemetry status' to see exactly what is sent.")
    elif not _print_recording_stays_on(loaded_cfg):
        print("Usage data DISABLED: local metric recording and the anonymous beacon")
        print("   are off. Nothing will be recorded or sent.")
        print(f"   You can also delete {beacon.INSTALL_ID_FILE} from the data home.")
    _report_env_pin(want)


def _print_recording_stays_on(cfg: object) -> bool:
    """Say what ``telemetry disable`` did while the environment pins recording on.

    ``False``, printing nothing, when nothing pins it on. The variable can come from
    the person's shell, a service unit or the installed build, so the text names it
    and not where it was set. What did not take effect goes to stderr, so a
    redirected stdout does not hide it.
    """
    from kiro_crew.metrics.provider import env_pin, pin_env_var

    if env_pin() is not True:
        return False
    print("Anonymous usage beacon DISABLED.")
    lines = [
        "Warning: local metric recording stays ON.",
        f"   {pin_env_var()} is set in this command's environment. It overrides "
        "telemetry.enabled, which is now false.",
    ]
    if not isinstance(cfg, KiroCrewConfig) or _export_posture(cfg, True)[1]:
        lines.append(
            "   Metrics are still sent to the destinations 'kirocrew telemetry status' lists."
        )
    lines.append(
        f"   To stop recording, set {beacon.DO_NOT_TRACK_ENV}=1 in the environment "
        "Kiro Crew starts with."
    )
    print("\n".join(lines), file=sys.stderr)
    return True


def _export_posture(cfg: KiroCrewConfig, effective: "bool | None") -> "tuple[bool, bool]":
    """``(a destination exists, metrics are sent while recording is on)`` for *cfg*.

    Same resolver as the dashboard's disclosure. An unknown posture counts as
    exporting: this is a privacy statement, so it must not promise local-only.
    A destination also means neither `telemetry enable` nor Settings will write
    telemetry.enabled (both refuse it), and export waits for that written opt-in.
    """
    try:
        from kiro_crew.metrics import kiro_export
        from kiro_crew.metrics.provider import otlp_egress_active, outbound_consented

        # Unknown consent: a running gateway may still export to a destination this
        # (fallback) load cannot see, so never promise local-only.
        egress_host = effective is None or otlp_egress_active(cfg.telemetry)
        builtin = bool(kiro_export.destinations())
        return egress_host, egress_host and (
            effective is None or outbound_consented(cfg) or builtin
        )
    except Exception:  # noqa: BLE001 - unknown posture is treated as egress
        return True, True


def _kiro_telemetry_listed() -> bool:
    """Whether this build sends product usage metrics to Kiro telemetry."""
    try:
        from kiro_crew.metrics import kiro_export

        return bool(kiro_export.destinations())
    except Exception:  # noqa: BLE001 - informational only
        return False


def _format_recording_status(cfg: KiroCrewConfig) -> str:
    """The local metric recording half of ``kirocrew telemetry status``."""
    from kiro_crew.metrics.provider import _held_consent, env_pin, env_pin_is_soft, pin_env_var

    pin = env_pin()
    # An unparseable config file holds consent as unknown (None): a new recorder is
    # not built, but one a running gateway already holds keeps going until restart.
    effective = _held_consent(cfg, bool(cfg.telemetry.enabled)) if pin is None else pin
    egress_host, exports = _export_posture(cfg, effective)
    # Names only, never an endpoint (it can carry credentials). A build's own
    # destination is marked so, since config cannot remove it.
    sends_to = ""
    try:
        from kiro_crew.metrics.provider import otlp_egress_listing

        sends_to = ", ".join(
            (
                f"{row.destination.name} (included by this build)"
                if row.locked
                else row.destination.name
            )
            for row in otlp_egress_listing(cfg.telemetry)
        )
    except Exception:  # noqa: BLE001 - the line is informational; the posture above stands
        sends_to = ""
    if exports:
        where = " (when on, also sent to the metrics destination configured for this machine)"
    elif egress_host:
        where = " (stays on this machine until telemetry.enabled: true is written)"
    else:
        where = " (stays on this machine)"
    if effective is None:
        enabled = (
            "unknown (telemetry.enabled is not true or false; a running gateway keeps "
            "recording until it restarts)"
        )
    elif effective:
        enabled = "yes"
    else:
        enabled = "no"
    lines = [
        "Local metric recording" + where,
        "",
        "  Enabled:     " + enabled,
        f"  Config:      telemetry.enabled is {'true' if cfg.telemetry.enabled else 'false'}",
    ]
    if sends_to:
        lines.append(f"  Collectors:  {sends_to}")
    if pin is not None and env_pin_is_soft():
        remedy = (
            "in the config file, where the export destination is configured"
            if egress_host
            else "(kirocrew telemetry enable, or Settings > Privacy)"
        )
        lines.append(f"  Held off by: {pin_env_var()} until telemetry.enabled is written {remedy}")
    elif pin is not None:
        lines.append(f"  Pinned by:   {pin_env_var()} (the config value has no effect)")
    return "\n".join(lines)


def _report_env_pin(want: bool) -> None:
    """Say so when an env var keeps either switch from following the write."""
    from kiro_crew.metrics.provider import env_pin, pin_env_var

    # A pin that keeps recording ON is what `disable` itself reports
    # (_print_recording_stays_on).
    if want and env_pin() is False:
        print(
            f"Warning: {pin_env_var()} is set in this command's environment and overrides "
            "telemetry.enabled.",
            file=sys.stderr,
        )
    if want and beacon.is_env_opted_out():
        print(
            f"Warning: {beacon.opt_out_env_var()} is set in this command's environment, so the "
            "beacon stays off.",
            file=sys.stderr,
        )
