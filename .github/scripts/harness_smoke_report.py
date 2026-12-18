"""Merge the weekly harness smoke's two runs into one record, and plan its issues.

Usage::

    harness_smoke_report.py --pin DIR --latest DIR --out summary.json \\
        [--issues ISSUES_DIR --plan-dir PLAN_DIR] [--run-url URL]

``--pin`` and ``--latest`` are the ``HARNESS_SMOKE_OUT`` directories of the two runs,
each holding ``<backend>.json`` from ``harness_smoke.py`` and the install's
``versions.json``, which the smoke step copies in only once every setup step has
passed. A harness with no record in a run is ``missing`` there: its session never
started, which is a red result. A directory with no ``versions.json`` is a run whose
install or setup failed (npm, the network, GitHub, the Strands venv): every harness
is ``no-run`` on that side, which measured no release and so is neither red nor green.

``summary.json``: per harness ``{pin: {version, status, failed, skipped}, latest:
{...}, verdict}``. Each side's sorted ``skipped`` list keeps unsupported scenarios
explicit without making the harness red. ``status`` is ``pass`` / ``fail`` / ``missing`` /
``no-run``; ``verdict`` is one of
``green``, ``red-latest`` (red at latest only: upstream drift, the one this files),
``red-pin`` (red at the pin: the lane's problem, not a release's), ``red-both`` and
``no-run`` (a side did not run: nothing is filed, created, commented or closed).

With ``--issues`` (``ISSUES_DIR/<label>.jsonl``, the label's issues one JSON object a
line, as kas-node-watch.yml reads them), ``--plan-dir`` gets one ``<backend>.plan``
line per harness with an action, and ``<backend>.md`` beside it with the body:

* ``create<TAB><title>``: red at latest, no open smoke issue under its label;
* ``comment<TAB><number><TAB><title>``: red at latest, the open smoke issue gets this
  week's result and its title moves to the release now red;
* ``close<TAB><number>``: green at latest, the open smoke issue is closed.

The exit status is 0, or 3 when either run has no ``versions.json``: the summary and
the plans are still written first, so the workflow acts on them and then fails the
run, which ``scheduled-failure-watch.yml`` reports as the infrastructure failure it is.

The latest leg installs with no lockfile, so its records are untrusted input to a job
that can write issues. Every version string (``versions.json``, ``agent_version``) is
checked against ``VERSION_SHAPE`` and becomes ``missing`` otherwise; a scenario status
outside ``STATUSES`` shows as ``-``; an error detail loses its backticks and line breaks.

Only issues this workflow filed are touched: author ``github-actions[bot]`` and a
title carrying ``SMOKE_MARK``. ``kas_node_watch.py`` leaves the same titles alone,
which is what lets both share the ``harness-watch-<id>`` label.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

#: ``main``'s exit status when a run did not set up: its plans are written, then the run fails.
NO_RUN_EXIT = 3
WATCH_LOGIN = "github-actions[bot]"
#: In every smoke issue's title, and in no pin-watch title (``kas_node_watch.SMOKE_MARK``).
SMOKE_MARK = "weekly smoke red on latest"
#: Each smoke backend's npm package, for the version a run measured.
PACKAGES = {
    "claude": "@agentclientprotocol/claude-agent-acp",
    "opencode": "opencode-ai",
    "pi": "pi-acp",
    "deepseek": "@deepseek-ai/dsh",
    "strands": "@strands-agents/cli",
    "goose": "goose",
}


#: What a release version may look like before it reaches an issue title or body.
VERSION_SHAPE = re.compile(r"[0-9A-Za-z.+-]{1,64}")
#: The scenario statuses ``harness_smoke.py`` writes; any other shows as ``-``.
STATUSES = ("pass", "fail", "skipped")


def safe_version(value: object) -> str:
    """*value* when it has a release version's shape, else ``"missing"``."""
    if isinstance(value, str) and VERSION_SHAPE.fullmatch(value):
        return value
    return "missing"


def _status(scenarios: dict, name: str) -> str:
    status = (scenarios.get(name) or {}).get("status")
    return status if status in STATUSES else "-"


def label(backend: str) -> str:
    return f"harness-watch-{backend}"


def title(backend: str, version: str) -> str:
    return f"{backend}: {SMOKE_MARK} {version}"


def _versions(directory: Path) -> dict | None:
    """The run's installed versions, or ``None`` when its install never finished."""
    path = directory / "versions.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _side(directory: Path, backend: str, versions: dict | None) -> dict:
    if versions is None:
        return {"version": "", "status": "no-run", "failed": [], "skipped": []}
    version = versions.get(PACKAGES.get(backend, ""))
    path = directory / f"{backend}.json"
    if not path.exists():
        return {"version": safe_version(version), "status": "missing", "failed": [], "skipped": []}
    record = json.loads(path.read_text(encoding="utf-8"))
    scenarios = record.get("scenarios") or {}
    failed = sorted(name for name, result in scenarios.items() if result.get("status") == "fail")
    skipped = sorted(
        name for name, result in scenarios.items() if result.get("status") == "skipped"
    )
    ok = record.get("ok") and not failed
    return {
        # The installed release; agentInfo.version is kept beside it, since some
        # harnesses report a version of their own (dsh 0.2.2-rc.5 answers 0.0.1).
        "version": safe_version(version or record.get("agent_version")),
        "agent_version": safe_version(record.get("agent_version")),
        "status": "pass" if ok else "fail",
        "failed": failed,
        "skipped": skipped,
        "scenarios": scenarios,
    }


def summarize(pin: Path, latest: Path) -> dict:
    pin_versions, latest_versions = _versions(pin), _versions(latest)
    out = {}
    for backend in sorted(PACKAGES):
        sides = {
            "pin": _side(pin, backend, pin_versions),
            "latest": _side(latest, backend, latest_versions),
        }
        red_pin = sides["pin"]["status"] != "pass"
        red_latest = sides["latest"]["status"] != "pass"
        verdict = {
            (False, False): "green",
            (False, True): "red-latest",
            (True, False): "red-pin",
            (True, True): "red-both",
        }[(red_pin, red_latest)]
        if pin_versions is None or latest_versions is None:
            verdict = "no-run"
        out[backend] = {**sides, "verdict": verdict}
    return out


def body(backend: str, entry: dict, run_url: str) -> str:
    pin, latest = entry["pin"], entry["latest"]
    lines = [
        f"The weekly harness smoke passes {backend} at the pin ({pin['version']}) and fails "
        f"it at latest ({latest['version']}).",
        "",
        "| Scenario | Pin | Latest |",
        "|---|---|---|",
    ]
    for name in ("turn", "tool_call", "permission", "cancel", "resume", "close"):
        at_pin = _status(pin.get("scenarios") or {}, name)
        at_latest = _status(latest.get("scenarios") or {}, name)
        lines.append(f"| {name} | {at_pin} | {at_latest} |")
    error = (latest.get("scenarios") or {}).get("error")
    if error:
        detail = " ".join(str(error.get("detail")).replace("`", "'").split())[:400]
        lines += ["", f"The session at latest failed: `{detail}`"]
    if latest["status"] == "missing":
        lines += ["", "No record at latest: the session did not start or the run died."]
    lines += [
        "",
        f"Run: {run_url}" if run_url else "Run: (no run URL given)",
        "",
        "Each failing scenario's detail is in the run's `harness-smoke` artifact. "
        "`docs/guides/harness-auto-update.md` is how the pin moves; this issue is "
        "closed by the smoke once latest passes again.",
    ]
    return "\n".join(lines) + "\n"


def plan(backend: str, entry: dict, issues: list[dict]) -> str:
    """The one action for *backend*'s smoke issue this week, or ``""`` for none."""
    if entry["verdict"] == "no-run":
        return ""
    open_smoke = [
        issue
        for issue in issues
        if issue.get("state") == "open"
        and issue.get("login") == WATCH_LOGIN
        and SMOKE_MARK in issue.get("title", "")
    ]
    if entry["verdict"] == "red-latest":
        due = title(backend, entry["latest"]["version"])
        if open_smoke:
            return f"comment\t{open_smoke[0]['number']}\t{due}"
        return f"create\t{due}"
    if entry["latest"]["status"] == "pass" and open_smoke:
        return f"close\t{open_smoke[0]['number']}"
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pin", type=Path, required=True)
    parser.add_argument("--latest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--issues", type=Path)
    parser.add_argument("--plan-dir", type=Path)
    parser.add_argument("--run-url", default="")
    args = parser.parse_args(argv)
    summary = summarize(args.pin, args.latest)
    args.out.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    for backend, entry in summary.items():
        print(
            f"{backend}: pin {entry['pin']['version']} {entry['pin']['status']}, "
            f"latest {entry['latest']['version']} {entry['latest']['status']} -> {entry['verdict']}"
        )
    if args.issues and args.plan_dir:
        args.plan_dir.mkdir(parents=True, exist_ok=True)
        for backend, entry in summary.items():
            path = args.issues / f"{label(backend)}.jsonl"
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            action = plan(backend, entry, [json.loads(line) for line in lines if line])
            (args.plan_dir / f"{backend}.plan").write_text(action, encoding="utf-8")
            if action.startswith(("create", "comment")):
                text = body(backend, entry, args.run_url)
                (args.plan_dir / f"{backend}.md").write_text(text, encoding="utf-8")
    not_run = [
        name
        for name, side in (("pin", args.pin), ("latest", args.latest))
        if _versions(side) is None
    ]
    if not_run:
        print(
            f"harness_smoke_report: no versions.json from the {' and '.join(not_run)} run "
            "(its install or setup failed): nothing was filed from it; failing the run.",
            file=sys.stderr,
        )
        return NO_RUN_EXIT
    return 0


if __name__ == "__main__":
    sys.exit(main())
