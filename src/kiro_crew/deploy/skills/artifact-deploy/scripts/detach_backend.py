#!/usr/bin/env python3
"""Detach a per-app backend from the shared KiroCrew CloudFront distribution.

Inverse of attach_backend.py: removes the '<slug>/api/*' cache behavior and the
origin it targeted (only if no other behavior / the default still uses it).
Append-only-safe; preserves everything else. Use for cleanup after a backend
stack is deleted, or from the reaper.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile


def aws(profile, region, *args):
    # Every AWS spawn from these LLM-facing helpers MUST route through the
    # sandbox chokepoint. An ImportError fallback that ran unsandboxed when
    # kiro_crew wasn't importable is exactly the environment an attacker would
    # arrange, so fail closed instead: standalone operators must run via the
    # package venv (pip install -e / the skill's documented invocation), never
    # bare python3 without kiro_crew on sys.path.
    try:
        from kiro_crew.deploy.engine import finish_aws_call, resolve_aws_bin
        from kiro_crew.platform_compat import CREATE_SUSPENDED
        from kiro_crew.sandbox import popen_limited, sandboxed_spawn_argv
        from kiro_crew.subprocess_utf8 import UTF8_TEXT
    except ImportError:
        sys.stderr.write(
            "error: kiro_crew package not importable — refusing to spawn AWS "
            "commands unsandboxed. Run this script with the KiroCrew venv "
            "python (see skills/artifact-deploy/SKILL.md).\n"
        )
        sys.exit(1)
    # Resolved absolutely (shared deploy-engine resolver) so a GUI-launched
    # gateway's minimal PATH still finds the CLI.
    cmd = (
        [resolve_aws_bin()]
        + (["--profile", profile] if profile else [])
        + ["--region", region, *args]
    )
    wrapped_argv, env, cleanup = sandboxed_spawn_argv(cmd)
    # Kernel RLIMIT ceiling on the child (fork bomb / FD / mem / CPU) — the
    # spawn-audit rule requires this on every sandbox-routed spawn; popen_limited
    # delivers it after exec via the spawn shim rather than in a fork child.
    # The timeout bounds an otherwise-unbounded synchronous AWS CLI call so a
    # stalled endpoint cannot hang the cleanup indefinitely.
    # The CLI writes UTF-8 because it inherits the PYTHONUTF8=1 that
    # ensure_utf8_console publishes; a locale decode would read that as the
    # Windows ANSI code page.
    try:
        rc, out, err = finish_aws_call(
            300,
            env,
            lambda: popen_limited(  # noqa: S603
                wrapped_argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=CREATE_SUSPENDED,  # finish_aws_call resumes it
                **UTF8_TEXT,
            ),
        )
    except subprocess.TimeoutExpired:
        sys.stderr.write(f"error: aws command timed out after 300s: {' '.join(cmd)}\n")
        sys.exit(1)
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass
    if rc != 0:
        sys.stderr.write(err)
        sys.exit(rc)
    return out


def _validate_args(profile: str, region: str, dist_id: str, slug: str) -> None:
    """Validate all argv before any aws call. Exit 2 on mismatch."""
    import re as _re

    # VERBATIM copy of kiro_crew.constants.AWS_PROFILE_NAME_PATTERN:
    # this script runs standalone (no package import), so the shared shape is
    # embedded literally and byte-equality is enforced by the drift guard in
    # test/test_aws_profile_charset.py. No leading '-' (option-shaped), '+'
    # admitted (IAM Identity Center names), \Z rejects trailing newlines,
    # length capped at 128.
    _PROFILE_RE = _re.compile(r"^[A-Za-z0-9_.+][A-Za-z0-9_.+-]{0,127}\Z")
    _REGION_RE = _re.compile(r"^[a-z]{2}-[a-z]+-\d+\Z")
    _DIST_ID_RE = _re.compile(r"^[A-Z0-9]{13,14}\Z")
    _SLUG_RE = _re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\Z")

    errors = []
    if profile and not _PROFILE_RE.match(profile):
        errors.append(
            f"--profile: invalid format: {profile!r} (allowed: letters, digits, "
            "'.', '_', '+', '-'; no leading '-'; max 128 chars — ':' and '/' "
            "are no longer accepted)"
        )
    if not _REGION_RE.match(region):
        errors.append(f"--region: not a valid AWS region: {region!r}")
    if not _DIST_ID_RE.match(dist_id):
        errors.append(f"--dist-id: must match CloudFront distribution ID pattern (13-14 uppercase alphanumeric): {dist_id!r}")
    if not _SLUG_RE.match(slug):
        errors.append(f"--slug: must be lowercase alphanumeric + hyphens, 1-63 chars: {slug!r}")
    if errors:
        for e in errors:
            sys.stderr.write(f"error: {e}\n")
        sys.exit(2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="")
    ap.add_argument("--region", required=True)
    ap.add_argument("--dist-id", required=True)
    ap.add_argument("--slug", required=True)
    a = ap.parse_args()
    profile = a.profile or ""

    _validate_args(profile, a.region, a.dist_id, a.slug)
    path_pattern = f"{a.slug}/api/*"

    gdc = json.loads(aws(profile, a.region, "cloudfront", "get-distribution-config",
                         "--id", a.dist_id, "--output", "json"))
    etag = gdc["ETag"]
    cfg = gdc["DistributionConfig"]

    cbs = cfg.get("CacheBehaviors") or {"Quantity": 0, "Items": []}
    items = cbs.get("Items", [])
    target = None
    kept = []
    for b in items:
        if b.get("PathPattern") == path_pattern:
            target = b.get("TargetOriginId")
        else:
            kept.append(b)
    if target is None:
        print(f"no behavior {path_pattern}; nothing to detach")
        return
    cbs["Items"] = kept
    cbs["Quantity"] = len(kept)
    cfg["CacheBehaviors"] = cbs

    # drop the origin only if nothing else references it
    still_used = cfg["DefaultCacheBehavior"].get("TargetOriginId") == target or any(
        b.get("TargetOriginId") == target for b in kept
    )
    if not still_used:
        origins = cfg["Origins"]
        origins["Items"] = [o for o in origins["Items"] if o.get("Id") != target]
        origins["Quantity"] = len(origins["Items"])

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp:
        json.dump(cfg, tmp)
    try:
        aws(profile, a.region, "cloudfront", "update-distribution", "--id", a.dist_id,
            "--distribution-config", f"file://{tmp.name}", "--if-match", etag, "--output", "json")
    finally:
        os.unlink(tmp.name)
    print(f"detached: {path_pattern} (origin {target}{'' if still_used else ' removed'})")


if __name__ == "__main__":
    main()
