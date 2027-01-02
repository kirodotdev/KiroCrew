"""Print a ready ``dashboard_write`` payload for pr-watch's ``lanes`` field.

Copied beside the crewmate's upkeep skill by ``dashboard_upkeep``. Reads each PR's
checks with ``gh`` and prints ``{"field": "lanes", "value": [...]}`` on stdout:

    python3 pr_watch_lanes.py --repo OWNER/NAME --pr 123 [--pr 124 ...]

``--pr`` takes what ``gh pr checks`` takes: ``123``, ``#123``, the PR's link or its
head branch. Each lane carries the PR's number.

Every lane gets owner ``""``: fill in who clears each red or skipped one before you
write it. Standard library only, so it runs wherever ``gh`` does.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

#: What gh reads as a PR number: one optional ``#``, then what Go's ``strconv.Atoi``
#: takes (an optional sign and ASCII digits, within int64). Anything else is a branch.
_GH_NUMBER = re.compile(r"#?([+-]?[0-9]+)")
_INT64 = 2**63

# gh's `bucket` for a check -> the four lane readings the page knows.
_STATE = {
    "fail": "fail",
    "cancel": "fail",
    "skipping": "skipped",
    "pending": "running",
    "pass": "pass",
}


def _no_checks_yet(out: subprocess.CompletedProcess[str]) -> bool:
    """gh's answer for a head with no check at all: exit 1, nothing on stdout."""
    err = out.stderr.strip()
    return (
        out.returncode == 1
        and err.startswith("no checks reported on the '")
        and err.endswith("' branch")
    )


def _gh(*args: str) -> str:
    out = subprocess.run(
        ["gh", *args], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False
    )
    # `gh pr checks` exits non-zero while checks are pending or failed and still prints
    # the JSON, so only an empty stdout is a failure -- except gh's answer for a head
    # with no check yet (just pushed, or every workflow filtered out): that PR has no
    # lane, and the other watched PRs keep theirs.
    if not out.stdout.strip():
        if args[:2] == ("pr", "checks") and _no_checks_yet(out):
            return "[]"
        sys.exit(f"gh {' '.join(args)} failed: {out.stderr.strip() or out.returncode}")
    return out.stdout


def _checks(repo: str, pr: str) -> list[dict[str, object]]:
    rows = json.loads(_gh("pr", "checks", pr, "--repo", repo, "--json", "name,bucket"))
    return rows if isinstance(rows, list) else []


def _number(repo: str, pr: str) -> int:
    """*pr*'s number as gh reads it; gh is asked for a link or a head branch."""
    match = _GH_NUMBER.fullmatch(pr)
    if match and -_INT64 <= int(match[1]) < _INT64:
        return int(match[1])
    return int(json.loads(_gh("pr", "view", pr, "--repo", repo, "--json", "number"))["number"])


def build(repo: str, prs: list[str]) -> dict[str, object]:
    lanes: list[dict[str, object]] = []
    for pr in prs:
        number: int | None = None
        for check in _checks(repo, pr):
            state = _STATE.get(str(check.get("bucket") or ""))
            if state is None:
                continue
            if number is None:
                number = _number(repo, pr)
            lanes.append(
                {"name": str(check.get("name") or ""), "state": state, "owner": "", "pr": number}
            )
    return {"field": "lanes", "value": lanes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, action="append")
    args = parser.parse_args()
    print(json.dumps(build(args.repo, args.pr)))


if __name__ == "__main__":
    main()
