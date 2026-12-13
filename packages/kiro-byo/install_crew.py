#!/usr/bin/env python3
"""Portable Kiro BYO -> KiroCrew installer entry point (Windows/macOS/Linux).

Run this script with the Python interpreter belonging to the target Crew
installation, or pass --crew-python to delegate to that interpreter. No target
is modified by the default probe or by an install without explicit opt-in.
For a bundled desktop Crew without an accessible Python interpreter use the
existing Crew App integration UI instead.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))


def _print_report(report: dict[str, object]) -> None:
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))


def _within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _checked_home(raw: Path | None, crew_package: Path, site_packages: Path) -> Path:
    if raw is None:
        raise ValueError("--app-home is required for installation/uninstallation; use the actual Crew App data directory")
    supplied = raw.expanduser()
    if supplied.is_symlink() or (hasattr(supplied, "is_junction") and supplied.is_junction()):
        raise ValueError("--app-home must not be a symlink/junction")
    home = supplied.resolve()
    if home.exists() and not home.is_dir():
        raise ValueError("--app-home is not a directory")
    if (home == Path(home.anchor)
            or _within(home, site_packages) or _within(site_packages, home)
            or _within(home, crew_package) or _within(crew_package, home)
            or _within(home, ROOT) or _within(ROOT, home)):
        raise ValueError("--app-home must be a separate writable App data directory, not the Crew installation or BYO source tree")
    return home


def _host_info() -> tuple[str, Path, Path]:
    from kiro_byo.host.integration_manager import IntegrationError, running_crew
    version, package, site = running_crew()
    if not version or version.lower() == "unknown":
        raise IntegrationError("KiroCrew runtime version unavailable: choose the Crew Python interpreter")
    if not (package / "__init__.py").is_file():
        raise IntegrationError("KiroCrew package directory is invalid")
    return version, package, site


def _probe(app_home: Path | None) -> tuple[dict[str, object], tuple[str, Path, Path] | None]:
    """Read-only source contract preflight; never write during inspection.

    The host-source seam is an optional compatibility mode. Its successful
    preflight is not a Windows Gateway/ACP/Worker E2E certification.
    """
    from kiro_byo.host.integration_manager import IntegrationError
    report: dict[str, object] = {
        "platform": platform.system(), "python": sys.executable,
        "product_version": (ROOT / "VERSION").read_text(encoding="utf-8").strip(),
        "release_approved": False, "crew_gateway_e2e": "not_verified",
        "deployment_mode": "source-guarded-acp-gateway",
        "source_contract": "not_checked",
        "tracked_host_seams": 0,
        "status": "refused",
    }
    try:
        version, package, site = _host_info()
        if app_home is not None:
            _checked_home(app_home, package, site)
        from kiro_byo.host.integration_manager import resolve_target
        target = resolve_target(ROOT, app_home)
        report.update(crew_version=version, crew_package=str(package),
                      status="preflight_pass", source_contract="pass",
                      tracked_host_seams=len(target.manifest.get("files") or []),
                      issues=[], note="Read-only source and permission contract validated; not a Windows E2E result")
        return report, (version, package, site)
    except (IntegrationError, OSError, ValueError) as exc:
        report.update(status="refused", error_type=type(exc).__name__, reason=str(exc))
        return report, None


def _recorded_host_matches(home: Path, package: Path, site: Path) -> bool:
    from kiro_byo.host.integration_manager import _read_json
    state = _read_json(home / "data" / "integration.json")
    if not state:
        return False
    try:
        return (Path(str(state.get("crew_package") or "")).resolve() == package.resolve()
                and Path(str(state.get("site_packages") or "")).resolve() == site.resolve())
    except (OSError, RuntimeError):
        return False



def _semantic_host_version_candidate(value: str) -> bool:
    # Grammar/minimum floor only; never accept a Crew patch by version alone.
    from kiro_byo.host.integration_manager import _crew12_version_candidate
    return _crew12_version_candidate(value)


def _acceptance_summary(probe: dict[str, object],
                        observed: dict[str, object] | None = None) -> dict[str, object]:
    """Privacy-minimal, read-only host acceptance *snapshot*, not certification.

    Never include file paths, error messages, identities, raw prompts or
    Provider settings. A non-Gateway CLI cannot attest in-Gateway ACP evidence.
    """
    observed = observed or {}
    source_ok = probe.get("status") == "preflight_pass" and probe.get("source_contract") == "pass"
    crew_version = str(probe.get("crew_version") or "unknown")
    seams = probe.get("tracked_host_seams")
    seams = seams if isinstance(seams, int) and not isinstance(seams, bool) else 0
    runtime_ok = observed.get("runtime_current") is True
    installed = observed.get("installed") is True
    if not source_ok:
        state = "source_contract_refused"
    elif not _semantic_host_version_candidate(crew_version):
        state = "unsupported_version_syntax"
    elif not runtime_ok:
        state = "runtime_stale_or_missing"
    elif not installed:
        state = "host_install_incomplete"
    else:
        state = "source_and_disk_runtime_match"
    return {
        "schema": "kiro_byo_host_acceptance.v1",
        "status": state,
        "platform": str(probe.get("platform") or "unknown") if probe.get("platform") in ("Windows", "Linux", "Darwin") else "unknown",
        # Versions are diagnostic metadata, not a whitelist of host binaries.
        # All 17 semantic source seams must have passed _probe first.
        "crew_version": crew_version if _semantic_host_version_candidate(crew_version) else "other_or_unknown",
        "host_compatibility_gate": "semantic_source_preflight",
        "source_contract": "pass" if source_ok else "refused",
        "tracked_seams": seams if source_ok else 0,
        "copied_runtime_matches_app": bool(source_ok and runtime_ok),
        "disk_install_complete": bool(source_ok and installed),
        "host_acp": "not_attestable_from_external_cli",
        "bot_worker_e2e": "not_verified",
        "windows_desktop_e2e": "not_verified",
        "real_provider_api": "not_verified",
        "release_approved": False,
    }


def execute(command: str, *, app_home: Path | None, apply: bool,
            crew_stopped: bool) -> tuple[dict[str, object], int]:
    from kiro_byo.host import integration_manager as manager
    report, host = _probe(app_home)
    if host is None:
        return (_acceptance_summary(report), 2) if command == "acceptance" else (report, 2)
    version, package, site = host
    if command == "probe":
        return report, 0 if report["status"] == "preflight_pass" else 2
    if command == "acceptance":
        if apply or crew_stopped:
            return {"schema": "kiro_byo_host_acceptance.v1", "status": "refused_mutation_flags",
                    "release_approved": False}, 2
        if app_home is None:
            return _acceptance_summary(report), 2
        try:
            # Read state only. In particular, this must not install patches,
            # start a Gateway, or claim ACP observations from another process.
            home = _checked_home(app_home, package, site)
            observed = manager.integration_status(ROOT, home)
        except (manager.IntegrationError, OSError, ValueError):
            return _acceptance_summary(report), 2
        summary = _acceptance_summary(report, observed)
        return summary, 0 if summary["status"] == "source_and_disk_runtime_match" else 2
    try:
        home = _checked_home(app_home, package, site)
        if command == "uninstall":
            if not _recorded_host_matches(home, package, site):
                report.update(status="refused", reason="recorded installation does not belong to this Crew Python environment")
                return report, 2
        if report["source_contract"] != "pass" and command == "install":
            report["status"] = "refused"
            return report, 2
        if not (apply and crew_stopped):
            report.update(status="dry_run", action=command,
                          next_step="Provide both --apply and --crew-stopped after shutting down all Crew Gateway/Worker processes")
            return report, 0
        if command == "install":
            result = manager.install_from_app(ROOT, home, version=report["product_version"],
                                             confirm_host_modification=True)
        elif command == "uninstall":
            result = manager.uninstall_from_app(ROOT, home)
        else:
            raise ValueError("unrecognized action")
        report.update(status="installed" if command == "install" else "uninstalled",
                      restart_required=bool(result.get("restart_required")),
                      result_ok=bool(result.get("ok")))
        return report, 0 if result.get("ok") else 2
    except (manager.IntegrationError, OSError, ValueError) as exc:
        report.update(status="refused", error_type=type(exc).__name__, reason=str(exc))
        return report, 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("probe", "acceptance", "install", "uninstall"))
    parser.add_argument("--crew-python", type=Path, help="Absolute path to the Python interpreter used by Crew")
    parser.add_argument("--app-home", type=Path, help="Actual data directory assigned to this BYO App by Crew")
    parser.add_argument("--apply", action="store_true", help="Explicitly allow changes to Crew files")
    parser.add_argument("--crew-stopped", action="store_true", help="Confirm Crew Gateway and Workers have been stopped")
    arguments = parser.parse_args(argv)
    if arguments.crew_python is not None:
        interpreter = arguments.crew_python.expanduser()
        if not interpreter.is_absolute() or not interpreter.is_file():
            _print_report({"status": "refused", "reason": "--crew-python must name an existing absolute Python interpreter path"})
            return 2
        # Reinvoke under the specified environment without shell interpolation,
        # and without recursively forwarding --crew-python.
        forwarded = [arguments.command]
        if arguments.app_home is not None:
            forwarded.extend(["--app-home", str(arguments.app_home)])
        if arguments.apply:
            forwarded.append("--apply")
        if arguments.crew_stopped:
            forwarded.append("--crew-stopped")
        try:
            return subprocess.run([str(interpreter), "-I", str(ROOT / "install_crew.py"), *forwarded],
                                  check=False).returncode
        except OSError as exc:
            _print_report({"status": "refused", "error_type": type(exc).__name__,
                           "reason": "Crew Python could not be started; confirm the interpreter path and permissions"})
            return 2
    report, status = execute(arguments.command, app_home=arguments.app_home,
                             apply=arguments.apply, crew_stopped=arguments.crew_stopped)
    _print_report(report)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
