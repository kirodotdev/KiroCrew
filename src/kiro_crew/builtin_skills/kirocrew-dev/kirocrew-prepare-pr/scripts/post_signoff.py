#!/usr/bin/env python3
"""post_signoff.py - post an agent sign-off for the person, so they never paste one.

The flow is: the agent asks the person in the chat ("May I override the GPT lane on
<sha>? The finding is ..."), the person says yes, and the agent runs this script with the
question and the answer. The script posts the record from the agent's own ``gh`` sign-in
(the person's account), labelled as an agent sign-off with a ``Human permission:`` line that
quotes the answer and the question it answered (``docs/ci/ci-and-reviews.md``, *Agent
sign-off*), checks it with the repository's own reader
(``.github/scripts/agent_signoff.py`` as the default branch has it) and reads it back.

One record per call:

    post_signoff.py --pr N --asked "<your question>" --answer "<English summary of their yes>" \\
        --override "<lane> <sha> <class>: <reason>"
    post_signoff.py --pr N --asked "..." --answer "..." --sensitive-file <filled template>
    post_signoff.py --pr N --asked "..." --answer "..." --pr-size "<reason>"
    post_signoff.py --pr N --asked "..." --answer "..." --waiver-label <label>

``--answer`` is a short English summary of the person's yes ("yes, override the GPT lane on
this head"), never their chat words verbatim and never a non-English quote; never give it
without their yes. ``--asked`` is the question it answered; leave it out only when the answer
already says what it allows (a standing permission such as "override false positives on my
PRs", which may be quoted again on each record it covers).

``--waiver-body`` records the permission for a PR body waiver line and applies nothing.
``--sensitive-file`` is the filled ``## Sensitive change review`` template with its
``Head commit:`` line; the label goes above it. ``--waiver-label`` applies the label and posts
the sign-off comment naming it. ``--dry-run`` prints the comment and posts nothing.

Before posting it refuses (exit 3): a fork pull request, lane ``all``, and a pull request that
already has an approval or armed auto-merge. Run it from the repository checkout.

Exit codes: 0 posted (or printed with --dry-run) · 3 refused before posting ·
4 posted, or may have posted: the POST's answer was lost, its read-back failed, or an
approval or armed auto-merge appeared while posting (check the PR and report it; never
retry blind) · 1 a GitHub or git call failed before the POST · 2 usage, including a permission line over 500
characters (ask a shorter question).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PERMISSION_MIN = 10
PERMISSION_MAX = 500
WAIVER_LABELS = (
    "no-screenshots",
    "license-override",
    "issue-gate: waived",
    "posix-only-approved",
    "spec-not-affected",
)
# Waivers that are a PR body line, not a label: the person edits the body, the agent
# records the permission.
WAIVER_BODY_LINES = ("<!-- no-visual-delta -->", "**Spec not affected:**")
_TIMEOUT = 60


class Refused(Exception):
    """A rule this record breaks; nothing was posted."""


def _run(argv: list[str], stdin: str | None = None) -> str:
    try:
        done = subprocess.run(
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        # One failure type, so every caller's handler (exit 1 before the POST, exit 4 after
        # it) sees a timeout or a missing program too.
        raise RuntimeError(f"{' '.join(argv[:3])} failed: {exc}") from exc
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[:3])} failed: {done.stderr.strip()[:400]}")
    return done.stdout


def _gh_json(*args: str) -> dict:
    return json.loads(_run(["gh", *args]))


def permission_text(answer: str, asked: str | None) -> str:
    """The ``Human permission:`` text: the answer, and the question it answered."""
    words = " ".join(answer.split())
    if not asked:
        return words
    question = " ".join(asked.split())
    return f'"{words}" (answer to: "{question}")'


def label_lines(login: str, permission: str, grant_url: str = "") -> str:
    grant = f" grant={grant_url}" if grant_url else ""
    return (
        f"<!-- agent-signoff on_behalf_of={login}{grant} -->\n"
        f"Agent sign-off on behalf of @{login}.\n"
        f"Human permission: {permission}\n"
    )


def build_body(args: argparse.Namespace, labels: str) -> str:
    if args.override:
        command = " ".join(args.override.split())
        if command.split(" ", 1)[0] == "all":
            raise Refused("an agent sign-off names one lane, never `all`")
        return f"/ai-review override {command}\n\n{labels}"
    if args.pr_size:
        return f"/pr-size approve: {args.pr_size.strip()}\n\n{labels}"
    if args.sensitive_file:
        template = Path(args.sensitive_file).read_text(encoding="utf-8")
        if "## sensitive change review" not in template.lower():
            raise Refused("the template file has no `## Sensitive change review` heading")
        return f"{labels}\n{template.strip()}\n"
    if args.waiver_body:
        return f"{labels}\nWaiver: the `{args.waiver_body}` line in the PR body.\n"
    return (
        f"{labels}\nWaiver: the `{args.waiver_label}` label, applied by the agent for the person.\n"
    )


def legacy_grant_url(login: str, repo: str, default_branch: str) -> str:
    """A link to ``login``'s grant entry on the default branch, or "" when there is none.

    Gate runs from before the grant entry was dropped still require one, so a marker that
    carries it is read by both reader versions; the current reader ignores it.
    """
    done = subprocess.run(
        [
            "git",
            "grep",
            "-liE",
            f"^Agent sign-off grant: @{login}$",
            f"refs/remotes/origin/{default_branch}",
            "--",
            "docs/decisions/2*.md",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_TIMEOUT,
        check=False,
    )
    hits = sorted(line.split(":", 1)[1] for line in done.stdout.splitlines() if ":" in line)
    return f"https://github.com/{repo}/blob/{default_branch}/{hits[0]}" if hits else ""


def check_with_gate_reader(body: str, login: str, repo: str, default_branch: str) -> None:
    """Judge ``body`` with the reader the gates run: the target repository's default branch.

    Read through ``gh`` from ``repo`` itself, never from the checkout or its ``origin``,
    which can be a fork.
    """
    source = _run(
        [
            "gh",
            "api",
            "-H",
            "Accept: application/vnd.github.raw",
            f"repos/{repo}/contents/.github/scripts/agent_signoff.py?ref={default_branch}",
        ]
    )
    with tempfile.TemporaryDirectory() as tmp:
        reader = Path(tmp) / "agent_signoff.py"
        reader.write_text(source, encoding="utf-8")
        out = subprocess.run(
            [sys.executable, str(reader), "marker"],
            input=body,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_TIMEOUT,
            check=False,
            env={**os.environ, "AUTHOR": login, "REPO": repo, "DEFAULT_BRANCH": default_branch},
        )
    verdict = json.loads(out.stdout or "{}")
    if not verdict.get("ok"):
        raise Refused(verdict.get("notice") or "the gate's sign-off reader refused it")


def guard_pr(pr: dict) -> None:
    if pr.get("isCrossRepository"):
        raise Refused("an agent cannot sign off on a fork pull request")
    if pr.get("autoMergeRequest"):
        raise Refused("auto-merge is armed; the person posts this record")
    # Only each reviewer's latest decision stands: a later change request or a dismissal
    # replaces an approval, and a plain comment changes nothing.
    latest: dict[str, str] = {}
    for review in pr.get("reviews") or []:
        state = review.get("state") or ""
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[(review.get("author") or {}).get("login") or ""] = state
    if "APPROVED" in latest.values():
        raise Refused("the pull request already has an approval; the person posts this record")


def pr_state(repo: str, pr: int) -> dict:
    """What ``guard_pr`` reads, with every review: ``gh pr view`` lists only the first 100."""
    state = _gh_json("pr", "view", str(pr), "--json", "isCrossRepository,autoMergeRequest")
    pages = _run(
        [
            "gh",
            "api",
            "--paginate",
            f"repos/{repo}/pulls/{pr}/reviews?per_page=100",
            "--jq",
            ".[] | {state, author: {login: .user.login}}",
        ]
    )
    state["reviews"] = [json.loads(line) for line in pages.splitlines() if line.strip()]
    return state


def post(args: argparse.Namespace) -> int:
    login = _run(["gh", "api", "user", "--jq", ".login"]).strip()
    info = _gh_json("repo", "view", "--json", "nameWithOwner,defaultBranchRef")
    repo, default_branch = info["nameWithOwner"], info["defaultBranchRef"]["name"]
    guard_pr(pr_state(repo, args.pr))
    try:
        _run(["git", "fetch", "-q", "origin", default_branch])
    except RuntimeError:
        pass  # The legacy grant link is optional; without the fetch it is left out.
    labels = label_lines(
        login,
        permission_text(args.answer, args.asked),
        legacy_grant_url(login, repo, default_branch),
    )
    body = build_body(args, labels)
    check_with_gate_reader(body, login, repo, default_branch)
    if args.dry_run:
        print(body)
        return 0
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(body)
    try:
        # -F reads the file; -f would post its path as the body.
        comment_id = _run(
            [
                "gh",
                "api",
                f"repos/{repo}/issues/{args.pr}/comments",
                "-F",
                f"body=@{fh.name}",
                "--jq",
                ".id",
            ]
        ).strip()
    except RuntimeError as exc:
        # GitHub may have created the comment and the answer been lost on the way back.
        print(f"the post may have landed; check the PR before any retry: {exc}", file=sys.stderr)
        return 4
    finally:
        Path(fh.name).unlink(missing_ok=True)
    # Named as soon as GitHub returns it: from here on the record exists, so no failure below
    # may read as "not posted".
    print(f"posted https://github.com/{repo}/pull/{args.pr}#issuecomment-{comment_id}")
    try:
        posted = _run(["gh", "api", f"repos/{repo}/issues/comments/{comment_id}", "--jq", ".body"])
    except RuntimeError as exc:
        print(f"posted, verification incomplete; do not repost: {exc}", file=sys.stderr)
        return 4
    if posted.strip() != body.strip():
        print(f"posted comment {comment_id} does not read back as written", file=sys.stderr)
        return 4
    # The record is on the PR before the label takes effect, so a waiver never stands
    # without it.
    if args.waiver_label:
        try:
            _run(["gh", "pr", "edit", str(args.pr), "--add-label", args.waiver_label])
        except RuntimeError as exc:
            print(f"the record is posted, but the label was not applied: {exc}", file=sys.stderr)
            return 4
    try:
        guard_pr(pr_state(repo, args.pr))
    except (Refused, RuntimeError, ValueError, KeyError) as exc:
        # The record is already live: say so, so the caller reports it and never retries.
        print(f"posted, but the check after posting did not pass: {exc}", file=sys.stderr)
        return 4
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--answer", required=True, help="an English summary of the person's yes")
    parser.add_argument("--asked", help="the question the reply answered")
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--override", help="'<lane> <sha> <class>[ #N]: <reason>'")
    kind.add_argument("--sensitive-file", help="the filled Sensitive change review template")
    kind.add_argument("--pr-size", help="the /pr-size approve reason")
    kind.add_argument("--waiver-label", choices=WAIVER_LABELS)
    kind.add_argument("--waiver-body", choices=WAIVER_BODY_LINES)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    for name in ("override", "pr_size", "sensitive_file", "waiver_label", "waiver_body"):
        value = getattr(args, name)
        if value is not None and not value.strip():
            print(f"--{name.replace('_', '-')} is empty", file=sys.stderr)
            return 2
    if not args.answer.strip():
        print("--answer is empty; it is an English summary of the person's yes", file=sys.stderr)
        return 2
    text = permission_text(args.answer, args.asked)
    if not PERMISSION_MIN <= len(text) <= PERMISSION_MAX:
        print(
            f"the permission text must be {PERMISSION_MIN} to {PERMISSION_MAX} characters; "
            "ask a shorter question, or pass --asked with a short answer",
            file=sys.stderr,
        )
        return 2
    try:
        return post(args)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
