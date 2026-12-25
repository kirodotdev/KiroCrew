#!/usr/bin/env python3
"""Move the KAS engine pin to a published release, and optionally open the PR.

Reads both releases back from the CDN that serves them (``<cdn>/kas/<version>/``):
each ``manifest.json`` must name its own version, and every file it lists must
serve the sha256 it records. Only then are the four constants in
``src/kiro_crew/acp/kas_pin.py`` rewritten:

    KAS_PIN_VERSION, KAS_PIN_MANIFEST_SHA256,
    the ``-al2[.<n>]`` suffix of KAS_PIN_AL2_VERSION, KAS_PIN_AL2_MANIFEST_SHA256

With ``--open-pr`` it then commits that one file on ``chore/kas-pin-<al2-version>``,
pushes the branch and opens a pull request against ``--base`` with ``gh``. The
git identity and ``GH_TOKEN`` are the caller's. Each step is decided from the
remote, so a rerun resumes: a PR for that branch in any state, or a base that
already pins the target, means nothing is left to do; a pushed branch without a
PR gets its PR; anything else builds the branch afresh from the base. The PR only
proposes: CI proves the pin and a person merges it.

With the workflow token: when the repository does not let workflows open pull
requests, the branch stays pushed and the tracking issue gets one comment per
branch with a link that opens the PR as the person who clicks it. A PR the token
does open gets a comment saying its CI starts on a person's first push.

With ``--find-newest`` it picks the target itself: the newest engine release past
the pin, on the pin's Node, whose normal and ``-al2[.<n>]`` manifests are both
served (the CDN cannot be listed, so it probes each candidate with a HEAD).

Example::

    python3 scripts/kas_pin_bump.py --cdn-base https://kas.crew.kiro.dev \\
        --version 0.66.157-node22.23.4 --al2-version 0.66.157-node22.23.4-al2 --open-pr
    python3 scripts/kas_pin_bump.py --cdn-base https://kas.crew.kiro.dev --find-newest --open-pr
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kas_bundle_publish as pub  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
PIN_FILE = Path("src/kiro_crew/acp/kas_pin.py")
TRACKING_ISSUE = 20727

#: Each constant the bump rewrites -> the one line that must hold it.
PATTERNS = {
    "version": re.compile(r'^KAS_PIN_VERSION = "([^"]+)"$', re.M),
    "sha256": re.compile(r'^KAS_PIN_MANIFEST_SHA256 = "([0-9a-f]{64})"$', re.M),
    "al2_suffix": re.compile(
        r'^KAS_PIN_AL2_VERSION = f"\{KAS_PIN_VERSION\}(-al2(?:\.\d+)?)"$', re.M
    ),
    "al2_sha256": re.compile(r'^KAS_PIN_AL2_MANIFEST_SHA256 = "([0-9a-f]{64})"$', re.M),
}
VERSION_RE = re.compile(r"\d+\.\d+\.\d+-node\d+\.\d+\.\d+")


def read_pin(text: str) -> dict[str, str]:
    """The four values the pin file holds now; exits unless each is on exactly one line."""
    values = {}
    for name, pattern in PATTERNS.items():
        hits = pattern.findall(text)
        if len(hits) != 1:
            sys.exit(f"{PIN_FILE}: expected one {pattern.pattern!r} line, found {len(hits)}")
        values[name] = hits[0]
    return values


def rewrite(text: str, new: dict[str, str]) -> str:
    """*text* with each constant's value replaced by ``new[name]``, nothing else touched."""
    read_pin(text)
    for name, pattern in PATTERNS.items():
        m = pattern.search(text)
        assert m is not None
        line = m.group(0)
        start, end = m.span(1)
        line = line[: start - m.start()] + new[name] + line[end - m.start() :]
        text = text[: m.start()] + line + text[m.end() :]
    return text


def _open(url: str, cdn_base: str):
    if not url.startswith(cdn_base.rstrip("/") + "/"):
        sys.exit(f"refusing to fetch outside {cdn_base}: {url}")
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https --cdn-base only (checked in main), read-only GET, bytes only hashed
    return urllib.request.urlopen(url, timeout=600)


def check_release(cdn_base: str, version: str) -> str:
    """sha256 of the release's manifest once every file it lists serves its sha256."""
    base = f"{cdn_base.rstrip('/')}/kas/{version}"
    with _open(f"{base}/manifest.json", cdn_base) as resp:
        raw = resp.read()
    manifest = json.loads(raw)
    if manifest.get("version") != version:
        sys.exit(f"{base}/manifest.json names version {manifest.get('version')!r}")
    refs = list(manifest["platforms"].values()) + list(manifest["node"]["builds"].values())
    for ref in refs:
        name = ref["file"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            sys.exit(f"bad file name in {base}/manifest.json: {name!r}")
        # *base* is the https --cdn-base and *name* a bare file name, checked above.
        served = pub._published_sha256(f"{base}/{name}")
        if served != ref["sha256"]:
            sys.exit(f"{base}/{name} serves sha256 {served}, manifest says {ref['sha256']}")
        print(f"  ✓ {version}/{name}")
    return hashlib.sha256(raw).hexdigest()


#: How far past the pinned engine release a search looks: this many patch
#: releases in the pinned minor, and as many in the next minor from .0.
#: shortcut: the CDN cannot be listed, so a release further out is not seen;
#: raise it, or have the publisher write an index, if releases outrun it.
SEARCH_SPAN = 100
#: AL2 republish revisions a search tries, newest first: -al2.<n> ... -al2.1, -al2.
AL2_REVISIONS = 9


def _served(cdn_base: str, version: str) -> bool:
    """True when ``<cdn>/kas/<version>/manifest.json`` answers 200 to a HEAD."""
    url = f"{cdn_base.rstrip('/')}/kas/{version}/manifest.json"
    if not url.startswith(cdn_base.rstrip("/") + "/"):
        sys.exit(f"refusing to fetch outside {cdn_base}: {url}")
    req = urllib.request.Request(url, method="HEAD")
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https --cdn-base only (checked in main), HEAD only
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):  # the bucket answers 403 for a missing key
            return False
        raise


def newest_published(cdn_base: str, pin: dict[str, str]) -> tuple[str, str] | None:
    """The newest engine release past the pin whose normal and AL2 releases are both
    served, as ``(version, al2_version)``; None when the pin is the newest.

    The Node is the pin's: a release on another Node needs its AL2 pieces rebuilt,
    which a person publishes and pins by hand."""
    engine, _, node = pin["version"].partition("-node")
    major, minor, patch = (int(x) for x in engine.split("."))
    candidates = [(major, minor, p) for p in range(patch + 1, patch + 1 + SEARCH_SPAN)]
    candidates += [(major, minor + 1, p) for p in range(SEARCH_SPAN)]
    for release in sorted(candidates, reverse=True):
        version = f"{'.'.join(map(str, release))}-node{node}"
        if not _served(cdn_base, version):
            continue
        for rev in range(AL2_REVISIONS, -1, -1):
            al2 = f"{version}-al2" + (f".{rev}" if rev else "")
            if _served(cdn_base, al2):
                return version, al2
    return None


def pr_body(old: dict[str, str], new: dict[str, str]) -> str:
    """A description in the repository's PR template shape."""
    old_al2 = old["version"] + old["al2_suffix"]
    new_al2 = new["version"] + new["al2_suffix"]
    return f"""## Problem / Motivation

**Goal:** Kiro Crew runs KAS engine release {new["version"]} instead of {old["version"]}.

A new engine release is published on the KAS CDN, so the pin in `{PIN_FILE}` is behind it.

## Why it matters

Until the pin moves, every install keeps running {old["version"]} and misses the fixes in the newer engine.

## Not a goal

- Adapting Kiro Crew to any change in the new engine. If CI finds one, a person adds the fix to this branch or holds the bump.

## What changed (motivation → approach → change)

The publish job built and uploaded `kas/{new["version"]}/` and its Amazon Linux 2 republish `kas/{new_al2}/`. `scripts/kas_pin_bump.py` then fetched both manifests back from the CDN, checked that every file each one lists serves its recorded sha256, and rewrote the four constants:

| Constant | Before | After |
|---|---|---|
| `KAS_PIN_VERSION` | `{old["version"]}` | `{new["version"]}` |
| `KAS_PIN_MANIFEST_SHA256` | `{old["sha256"]}` | `{new["sha256"]}` |
| `KAS_PIN_AL2_VERSION` | `{old_al2}` | `{new_al2}` |
| `KAS_PIN_AL2_MANIFEST_SHA256` | `{old["al2_sha256"]}` | `{new["al2_sha256"]}` |

## Backwards compatibility

Compatible: a release pins one engine version by its manifest digest; the earlier version stays published for the releases that pin it.

Removes nothing: only the four pin constants change.

## Tests

CI's pin and install tests (`test/test_kas_pin.py` and the KAS install tests) check the new pin. This PR stays red until a person re-captures the bundle-route live fixtures under `test/fixtures/acp_frames/kas/` at the new engine on this branch: `test/test_real_adapter_fixture_pins.py` holds each of them to `KAS_PIN_ENGINE_RELEASE`, and `test/fixtures/acp_frames/README.md` says how.

## Manual verification

Before merging, a maintainer re-captures the bundle-route live fixtures on this branch and runs a chat on the new engine, with a `/compact` in a conductor's chat (see `packaging/kas-al2/README.md`, "New engine releases").

## Real-machine verification

N/A -- this PR changes four constants; the bump script read every published file back from the CDN before opening it.

## Related Issues

Part of #{TRACKING_ISSUE}

## Checklist

- [x] A Conventional Commits title (`feat|fix|docs|style|refactor|perf|test|chore|ci|build|revert: ...`); PR Hygiene does not count commits
- [ ] Existing tests pass and new tests added for new functionality
- [x] Self-review completed; code follows project style guidelines
- [x] Documentation updated (if applicable)
- [x] No secrets, credentials, or internal references in the diff

## Contribution License Agreement

Contributed under the project's Apache-2.0 license.
"""


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
        timeout=300,
    )


def _prs_for(branch: str) -> list[dict]:
    """Every PR, in any state, whose head is *branch*."""
    out = subprocess.run(
        ["gh", "pr", "list", "--head", branch, "--state", "all", "--json", "number,state"],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=300,
    ).stdout
    return json.loads(out or "[]")


def branch_for(new: dict[str, str]) -> str:
    """One branch per pin target: both versions, so an AL2-only revision gets its own."""
    return f"chore/kas-pin-{new['version']}{new['al2_suffix']}"


#: What GitHub answers when this repository does not let Actions open pull requests.
REFUSED = "not permitted to create or approve pull requests"
#: Comment on a PR the workflow token opened: such a PR starts no CI run.
BOT_PR_NOTE = (
    "This PR was opened by the workflow token, so no CI workflow started for it. "
    "CI starts on the first push by a person (the fixture re-capture this bump needs), "
    "or when a person closes and reopens it."
)
#: The identity the workflow token posts as. Only its comments count as "already
#: asked": anyone can write the marker in a comment on a public issue.
HAND_OFF_AUTHOR = "github-actions[bot]"
#: A compare link longer than this goes out without the body in its query.
MAX_LINK = 7000


def _gh(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["gh", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
        timeout=300,
    )


def hand_off_marker(branch: str) -> str:
    return f"<!-- kas-pin-bump branch={branch} -->"


def hand_off(branch: str, base: str, title: str, body: str) -> None:
    """Ask a person, once per branch, to open the PR the workflow token may not.

    The comment on the tracking issue carries a compare link that opens the PR as
    whoever clicks it, and a PR a person opens runs every CI lane."""
    marker = hand_off_marker(branch)
    seen = _gh(
        "api",
        f"repos/{{owner}}/{{repo}}/issues/{TRACKING_ISSUE}/comments",
        "--paginate",
        "--jq",
        f'.[] | select(.user.login == "{HAND_OFF_AUTHOR}") | .body',
        check=True,
    ).stdout
    if marker in seen:
        print(f"#{TRACKING_ISSUE} already links {branch}; nothing to do")
        return
    slug = _gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner", check=True)
    url = f"https://github.com/{slug.stdout.strip()}/compare/{base}...{branch}?expand=1"
    link = url + "&" + urllib.parse.urlencode({"title": title, "body": body})
    folded = ""
    if len(link) > MAX_LINK:
        link = url + "&" + urllib.parse.urlencode({"title": title})
        folded = f"\n\n<details><summary>PR description</summary>\n\n{body}\n\n</details>"
    note = (
        f"{marker}\nThe KAS pin bump pushed `{branch}`, but this repository does not "
        f"let workflows open pull requests. [Open the bump PR]({link}) as yourself: a PR a "
        "person opens runs every CI lane. It then needs the bundle-route fixture re-capture "
        "its description names before it can merge." + folded
    )
    _gh("issue", "comment", str(TRACKING_ISSUE), "--body", note, check=True)
    print(f"Branch {branch} pushed; asked for the PR on #{TRACKING_ISSUE}")


def open_pr(new: dict[str, str], base: str) -> None:
    """Propose the bump once, deciding every step from the remote, never this checkout.

    Done when a PR for the target's branch exists in any state (a closed one is a
    person's answer, not reopened) or ``origin/<base>`` already pins the target. A
    pushed branch without a PR gets its PR. Otherwise the branch is built afresh from
    ``origin/<base>`` and pushed, so a rerun after any earlier failure (a commit that
    never left this checkout included) ends with the same one-commit branch and PR.
    """
    branch = branch_for(new)
    prs = _prs_for(branch)
    if prs:
        print(f"{branch} already has PR #{prs[0]['number']} ({prs[0]['state']}); nothing to do")
        return
    # In full: git reads a short origin/<base> as a local branch or tag of that name first.
    base_ref = f"refs/remotes/origin/{base}"
    base_text = _git("show", f"{base_ref}:{PIN_FILE.as_posix()}").stdout
    old = read_pin(base_text)
    if old == new:
        print(f"origin/{base} already pins {new['version']}{new['al2_suffix']}; nothing to do")
        return
    title = f"chore(kas): bump the engine pin to {new['version']} ({new['al2_suffix'].lstrip('-')})"
    if _git("ls-remote", "--exit-code", "--heads", "origin", branch, check=False).returncode == 0:
        print(f"origin already has {branch} but no PR for it; opening the PR")
    else:
        # Only the pin file is reset: it is rewritten from the base's copy below.
        _git("checkout", "HEAD", "--", str(PIN_FILE))
        _git("checkout", "-B", branch, base_ref)
        (REPO / PIN_FILE).write_text(rewrite(base_text, new), encoding="utf-8")
        _git("add", "--", str(PIN_FILE))
        # --only: whatever else is staged in this checkout stays out of the bot's commit.
        _git(
            "commit", "--only", "-m", title, "-m", f"Part of #{TRACKING_ISSUE}", "--", str(PIN_FILE)
        )
        _git("push", "origin", f"HEAD:refs/heads/{branch}")
    body = pr_body(old, new)
    made = _gh("pr", "create", "--base", base, "--head", branch, "--title", title, "--body", body)
    if made.returncode == 0:
        # A PR the workflow token opens starts no workflow, so CI waits for a person.
        _gh("pr", "comment", branch, "--body", BOT_PR_NOTE, check=True)
        print(made.stdout.strip())
        return
    if REFUSED not in made.stderr:
        sys.stderr.write(made.stderr)
        sys.exit(f"gh pr create failed (exit {made.returncode})")
    hand_off(branch, base, title, body)


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--cdn-base", required=True, help="https:// url serving kas/<version>/")
    ap.add_argument("--version", help="e.g. 0.66.157-node22.23.4")
    ap.add_argument("--al2-version", help="--version plus -al2 or -al2.<n>")
    ap.add_argument(
        "--find-newest",
        action="store_true",
        help="instead of --version/--al2-version: the newest release past the pin with both served",
    )
    ap.add_argument("--open-pr", action="store_true", help="commit, push a branch, open the PR")
    ap.add_argument("--base", default="main")
    args = ap.parse_args()
    if not args.cdn_base.lower().startswith("https://"):
        ap.error("--cdn-base must be an https:// url")
    pin_path = REPO / PIN_FILE
    text = pin_path.read_text(encoding="utf-8")
    old = read_pin(text)
    if args.find_newest:
        if args.version or args.al2_version:
            ap.error("--find-newest takes no --version or --al2-version")
        found = newest_published(args.cdn_base, old)
        if found is None:
            print(f"Nothing newer than {old['version']} is published with its AL2 release.")
            if args.open_pr:
                # A run stopped after its push still gets its PR.
                open_pr(old, args.base)
            return
        args.version, args.al2_version = found
        print(f"Newest published: {args.version} and {args.al2_version}")
    elif not (args.version and args.al2_version):
        ap.error("give --version and --al2-version, or --find-newest")
    if not VERSION_RE.fullmatch(args.version):
        ap.error("--version must look like 0.66.157-node22.23.4")
    suffix = args.al2_version.removeprefix(args.version)
    if suffix == args.al2_version or not re.fullmatch(r"-al2(?:\.\d+)?", suffix):
        ap.error("--al2-version must be --version plus -al2 or -al2.<n>")

    if old["version"] == args.version and old["al2_suffix"] == suffix:
        print(f"{PIN_FILE} already pins {args.version}")
        if args.open_pr:
            open_pr(old, args.base)
        return
    new = {
        "version": args.version,
        "sha256": check_release(args.cdn_base, args.version),
        "al2_suffix": suffix,
        "al2_sha256": check_release(args.cdn_base, args.al2_version),
    }
    pin_path.write_text(rewrite(text, new), encoding="utf-8")
    print(f"Rewrote {PIN_FILE}:")
    for name in PATTERNS:
        print(f"  {name}: {old[name]} -> {new[name]}")
    if args.open_pr:
        open_pr(new, args.base)


if __name__ == "__main__":
    main()
