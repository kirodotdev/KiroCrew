#!/usr/bin/env python3
"""KAS Node watch: does nodejs.org have a newer Node than the KAS pin bundles?

`.github/workflows/kas-node-watch.yml` runs this weekly. The pinned Node is the
part of `KAS_PIN_VERSION` after `-node`, read from `kas_pin.py` with `ast`, never
by importing it. The newest release of the same major in nodejs.org's
`index.json` is compared as an integer tuple; a newer major does not count. The
`ec2-node` row compares the Node the Run on AWS bootstrap installs, its template's
`NODE_V=v<x.y.z>` line, the same way.

The same run checks each agent harness's pin, a row of `ROWS` each: behind when a
release published after the pin is `AGED_DAYS` old, or, for a list with no dates,
when its newest release is not the pin. Its title names the pin alone.

When the pin is behind, print the title of the issue that tracks it; write its
body too unless an issue under the row's label already has that title, and write
the numbers of the watch's own open issues with another title, for the workflow
to close. When the pin is current, print nothing. Both exit 0. A malformed pin,
release list or issue list exits 1.

`--bumps` reads only: it prints the row, issue number and branch of each `AUTO` row
that is due an upgrade pull request now.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple

PIN_NAME = "KAS_PIN_VERSION"
PIN_PATH = "src/kiro_crew/acp/kas_pin.py"
WORKFLOW_PATH = ".github/workflows/kas-node-watch.yml"
GUIDE_PATH = "docs/guides/harness-auto-update.md"
#: The account the workflow's token files issues as. Only its issues are closed.
WATCH_LOGIN = "github-actions[bot]"
#: In the title of every issue harness-smoke-weekly.yml files under a row's label.
#: Those are the smoke's, not this watch's, so the close list leaves them alone.
SMOKE_MARK = "weekly smoke red on latest"
#: A release counts once it has been out this long, the wait Dependabot is given.
AGED_DAYS = 7
NPM = "https://registry.npmjs.org/"


class Pin(NamedTuple):
    """One watched pin. Two pins of one harness share a `row`.

    `key` is a top-level Python name, a JSON dependency, the `KEY=v<x.y.z>` line of a
    `.yaml` template's shell, or `""` for a one-line file. A Python name holding a pip
    requirement (`name==X`) pins the release after `==`.
    `ci` is `bot` when the Real Adapter Contract lane installs the package from its npm
    manifest, `lane` when the lane runs it from another pin, else `""`.
    `url` is the release list: `""` its npm entry, `github:<owner>/<repo>` its GitHub
    releases, or a URL: a PyPI project's JSON (`_PYPI`), the ACP registry, a manifest.
    """

    row: str
    package: str
    file: str
    key: str
    ci: str = ""
    url: str = ""


_ACP = "src/kiro_crew/acp/"
_TURN = _ACP + "client_turn_control.py"
_LAUNCH = "src/kiro_crew/agent_sdk/backends_launch.py"
_LANE = "test/real_adapters/package.json"
_AGY = _ACP + "harness/antigravity.py"
_CLAUDE = "@agentclientprotocol/claude-agent-acp"
_PI = "@earendil-works/pi-coding-agent"
_GOOSE = "github:aaif-goose/goose"
_REGISTRY = "https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json"
_KIRO = "https://prod.download.cli.kiro.dev/stable/latest/manifest.json"
_PYPI = "https://pypi.org/pypi/{}/json"
_STRANDS_LOCK = "test/real_adapters/strands-requirements"
_EC2 = "src/kiro_crew/cloud/templates/kirocrew-ec2.yaml"
_NODEJS = "https://nodejs.org/dist/index.json"
#: The manifest Google's agy installer reads (``version``, ``url``, ``sha512``).
_AGY_CLI = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json"

PINS: tuple[Pin, ...] = (
    Pin("node", "node", PIN_PATH, PIN_NAME, url=_NODEJS),
    Pin("ec2-node", "node", _EC2, "NODE_V", url=_NODEJS),
    Pin("claude", _CLAUDE, _ACP + "client_claude_session.py", "CLAUDE_ACP_TESTED_VERSION", "bot"),
    Pin("codex", "@agentclientprotocol/codex-acp", _LAUNCH, "CODEX_ACP_TESTED_VERSION", "bot"),
    Pin("opencode", "opencode-ai", _LANE, "opencode-ai", "bot"),
    Pin("pi", "pi-acp", _LAUNCH, "PI_ACP_TESTED_VERSION", "bot"),
    Pin("pi", _PI, _LANE, _PI, "bot"),
    Pin("goose", "aaif-goose/goose", _LAUNCH, "GOOSE_TESTED_VERSION", "lane", _GOOSE),
    Pin("deepseek", "@deepseek-ai/dsh", _TURN, "DEEPSEEK_DSH_TESTED_VERSION", "bot"),
    Pin("copilot", "@github/copilot", _LAUNCH, "COPILOT_VERIFIED_VERSION"),
    Pin("strands", "@strands-agents/cli", _LAUNCH, "STRANDS_VERIFIED_VERSION", "bot"),
    # The Python packages the CLI's project worker imports, installed by the lane from
    # the hash lock beside its npm manifest.
    *(
        Pin("strands", name, _LAUNCH, key, "lane", _PYPI.format(name))
        for name, key in (
            ("strands-harness", "STRANDS_PYTHON_REQUIREMENT"),
            ("strands-agents", "STRANDS_AGENTS_REQUIREMENT"),
        )
    ),
    # Its only pin is the tested line, so a release inside that line is not newer.
    Pin("mimocode", "@mimo-ai/cli", _ACP + "harness/mimocode.py", "_MIMOCODE_TESTED_VERSION"),
    Pin("antigravity", "antigravity-acp", _AGY, "ANTIGRAVITY_VERIFIED_VERSION", url=_REGISTRY),
    Pin(
        "antigravity-cli",
        "agy",
        _ACP + "harness/antigravity_cli.py",
        "ANTIGRAVITY_CLI_VERIFIED_VERSION",
        url=_AGY_CLI,
    ),
    Pin("kiro-cli", "kiro-cli", "packaging/kiro-cli-version", "", url=_KIRO),
)
ROWS: dict[str, list[Pin]] = {}
for _pin in PINS:
    ROWS.setdefault(_pin.row, []).append(_pin)
#: Backend ids of a row not named for one: Kiro CLI's is `""`, and KAS relays through it.
BACKENDS = {"kiro-cli": ("", "kas")}
#: Rows an upgrade pull request is opened for with no person starting it (`GUIDE_PATH`).
#: The others need a sign-in to re-take a recording, or are left out on purpose.
AUTO = ("claude", "codex", "opencode", "pi", "goose", "deepseek", "strands")
#: The one branch a row's upgrade pull request is opened from, so a row has one at a time.
BUMP_BRANCH = "chore/auto-update-{}"

#: Files a bump moves beside the pins and, for a row the lane runs, the lane's own.
_MOVES = {
    "claude": ("packaging/acp-adapters/package.json",),
    "goose": ("test/real_adapters/goose.json", _ACP + "client_goose_session.py"),
    "deepseek": (_LAUNCH,),
    "strands": (_STRANDS_LOCK + ".in", _STRANDS_LOCK + ".txt"),
    "kiro-cli": ("packaging/kiro-cli-sha256", "src/kiro_crew/cloud/templates/kirocrew-ec2.yaml"),
}

_BODY = """{pins}

A bump moves these together, in one pull request:
- each pin above
{moves}

Sign-in: the pins, a lockfile and the probe's expectations need none. Re-taking a \
recording needs what its `_meta.note` says its drive used; for a real model that is a \
sign-in or a key.

{ci}

This watch closes this issue itself once the pin moves. Closing it by hand keeps the \
watch quiet until the pin moves; a newer release files nothing new.

<sub>Filed by `{workflow}`.</sub>
"""


def parse_version(text: str) -> tuple[int, int, int]:
    """`22.23.4` or `v22.23.4` as an integer tuple; anything else is an error."""
    parts = text.removeprefix("v").split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"not a release version: {text!r}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def top_level(source: str, name: str) -> object:
    """The literal a module's top-level `name = ...` assigns."""
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            return ast.literal_eval(node.value)
    raise ValueError(f"no top-level {name} assignment")


def pinned_node(pin_source: str) -> str:
    """The Node after `-node` in the top-level `KAS_PIN_VERSION` string."""
    value = top_level(pin_source, PIN_NAME)
    if not isinstance(value, str) or "-node" not in value:
        raise ValueError(f"{PIN_NAME} has no -node<N> part: {value!r}")
    node_version = value.split("-node", 1)[1]
    parse_version(node_version)
    return node_version


def newest_of_major(index: object, major: int) -> str:
    """The newest `X.Y.Z` of `major` in an index.json list, by integer tuple."""
    if not isinstance(index, list):
        raise ValueError("index is not a list")
    best: tuple[int, int, int] | None = None
    for entry in index:
        if not isinstance(entry, dict) or not isinstance(entry.get("version"), str):
            raise ValueError(f"index entry without a version string: {entry!r}")
        version = entry["version"]
        if not version.startswith(f"v{major}."):
            continue
        parsed = parse_version(version)
        if best is None or parsed > best:
            best = parsed
    if best is None:
        raise ValueError(f"index lists no Node {major}.x release")
    return ".".join(str(part) for part in best)


#: Each Node row's issue: what holds the pin, and how a person moves it.
_NODE_ROWS = {
    "node": (
        "KAS pin bundles",
        f"The pin is `{PIN_NAME}` in `{PIN_PATH}`; its `-node<N>` part is the"
        ' bundled Node. To move it, follow the "Node patch release" row of'
        ' "When to rebuild" in `packaging/kas-al2/README.md`.',
    ),
    "ec2-node": (
        "Run on AWS bootstrap pins",
        f"The pin is `NODE_V` in `{_EC2}`, beside a `NODE_SHA` for each architecture."
        " To move it, take both sums from the release's `SHASUMS256.txt` once its"
        " `SHASUMS256.txt.asc` verifies against the Node release keys, and move the"
        " same literals in `test/test_cloud_ec2.py` and the version"
        " `docs/system-specs/modules/cloud.md` names.",
    ),
}


def issue_title(pinned: str, newest: str, row: str = "node") -> str:
    return f"{_NODE_ROWS[row][0]} Node {pinned}; Node {newest} is out"


def issue_body(pinned: str, newest: str, row: str = "node") -> str:
    lead, move = _NODE_ROWS[row]
    major = pinned.split(".", 1)[0]
    return (
        f"The {lead} Node {pinned}, and nodejs.org now lists Node {newest}"
        f" as the newest {major}.x release.\n"
        "\n"
        f"{move}\n"
        "\n"
        "This watch closes this issue itself once the pin is current, or when a newer"
        f" {major}.x release supersedes it. Closing it by hand without moving the pin"
        f" keeps the watch quiet about Node {newest} until the next {major}.x release.\n"
        "\n"
        f"<sub>Filed by `{WORKFLOW_PATH}`.</sub>\n"
    )


def due(pinned: str, index: object, row: str = "node") -> tuple[str, str] | None:
    """`(title, body)` of the issue that tracks a Node pin behind its major, else None."""
    newest = newest_of_major(index, parse_version(pinned)[0])
    if parse_version(newest) <= parse_version(pinned):
        return None
    return issue_title(pinned, newest, row), issue_body(pinned, newest, row)


def read_pin(root: Path, pin: Pin) -> str:
    """The value `pin` names, as its file under `root` holds it."""
    text = (root / pin.file).read_text(encoding="utf-8")
    value: object = text.strip()
    if pin.file.endswith(".json"):
        value = json.loads(text)["dependencies"][pin.key]
    elif pin.file.endswith(".yaml"):
        value = next(
            line.strip().removeprefix(f"{pin.key}=v")
            for line in text.splitlines()
            if line.strip().startswith(f"{pin.key}=")
        )
    elif pin.key:
        value = top_level(text, pin.key)
        if isinstance(value, str) and "==" in value:
            value = value.rpartition("==")[2].strip()
    if isinstance(value, tuple):
        value = ".".join(str(number) for number in value)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{pin.file}: no pin at {pin.key!r}: {value!r}")
    return value


def listed_releases(pin: Pin, doc: Any) -> dict[str, str] | str:
    """Release -> publish date from a list that dates them, else its newest release."""
    if not pin.url:  # the npm registry
        return {v: at for v, at in doc["time"].items() if v not in ("created", "modified")}
    if isinstance(doc, list):  # `gh release list --json`; its tags carry a `v`
        return {
            entry["tagName"].removeprefix("v"): entry["publishedAt"]
            for entry in doc
            if not entry["isDraft"] and not entry["isPrerelease"]
        }
    if "releases" in doc:  # PyPI: a release dates from its first file not yanked
        return {
            version: min(file["upload_time_iso_8601"] for file in kept)
            for version, files in doc["releases"].items()
            if (kept := [file for file in files if not file.get("yanked")])
        }
    if "agents" in doc:  # the ACP registry
        return str(next(a["version"] for a in doc["agents"] if a["id"] == pin.package))
    return str(doc["version"])  # the kiro-cli manifest


def rank(version: str) -> tuple[tuple[int, ...], bool, tuple[tuple[int, int, str], ...]]:
    """Where a release sorts: by its numbers, then a plain release above its prereleases.

    A name that is not numbers (a `stable` tag) sorts below every release. In a
    prerelease a number sorts below a word, so the two are never compared with each other.
    """
    core, _, pre = version.partition("-")
    if not all(part.isdigit() for part in core.split(".")):
        return (), False, ()
    extra = [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in pre.split(".")]
    return tuple(int(part) for part in core.split(".")), not pre, tuple(extra) if pre else ()


def newer_release(pinned: str, listed: dict[str, str] | str, cutoff: str) -> str:
    """The highest release above `pinned`, published after it and by `cutoff`, else `""`.

    A plain release always counts; a prerelease counts for a prerelease pin with the
    same word after `-` (`rc`). A pin that names a line (`0.1`) owns every release
    of that line. A patch to an older line published after the pin is not newer: an
    upgrade pull request takes its target from here and must never move a pin down.
    """
    # shortcut: a list with no dates is compared by inequality, so a list that lags the
    # pin reads as newer; order it by `rank` when such a row is upgraded by itself.
    if isinstance(listed, str):
        return "" if listed == pinned else listed
    words = ("", pinned.partition("-")[2].split(".")[0])
    own = [v for v in listed if v == pinned or v.startswith(pinned + ".")]
    since = min((listed[v] for v in own), default="")
    newer = [
        v
        for v, at in listed.items()
        if v not in own
        and v.partition("-")[2].split(".")[0] in words
        and since < at <= cutoff
        and rank(v) > rank(pinned)
    ]
    return max(newer, key=rank, default="")


def aged_cutoff(now: datetime) -> str:
    """The publish time a release must be at or before to count: `AGED_DAYS` before `now`."""
    return (now - timedelta(days=AGED_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")


def harness_title(row: str, root: Path) -> str:
    """The title of the issue that tracks a harness row behind at the pins `root` holds."""
    pinned = " and ".join(read_pin(root, pin) for pin in ROWS[row])
    return f"{row}: pinned {pinned}, a newer release is out"


def harness_due(
    row: str, root: Path, docs: list[Any], now: datetime, repo: str
) -> tuple[str, str] | None:
    """`(title, body)` of the issue that tracks a harness row that is behind, else None."""
    pins = ROWS[row]
    cutoff = aged_cutoff(now)
    lines, behind = [], False
    for pin, doc in zip(pins, docs, strict=True):
        pinned, listed = read_pin(root, pin), listed_releases(pin, doc)
        new = newer_release(pinned, listed, cutoff)
        behind = behind or bool(new)
        state = f"no newer release is {AGED_DAYS} days old"
        if new and isinstance(listed, str):
            state = f"{new} is out (its release list carries no dates)"
        elif new:
            state = f"{new} ({listed[new][:10]}) is the newest release {AGED_DAYS} days old or more"
        where = f"`{pin.key}` in `{pin.file}`" if pin.key else f"`{pin.file}`"
        lines.append(f"- `{pin.package}` is pinned to {pinned} ({where}); {state}.")
    if not behind:
        return None
    kind = pins[0].ci
    moves = [*_MOVES.get(row, ())]
    if kind == "bot":
        moves += [_LANE, "test/real_adapters/package-lock.json"]
    if kind:
        moves.append("test/real_adapters/harness_probe/expectations.json")
    moves = [f"`{path}`" for path in moves]
    if row not in BACKENDS:
        moves.append(f"the live recordings under `test/fixtures/acp_frames/{row}/`, re-taken")
    ci = "No CI line, and no lane runs it. A person moves these pins."
    if row in AUTO:
        ci = (
            f"The weekly job of https://github.com/{repo}/blob/main/{GUIDE_PATH} opens one"
            f" upgrade pull request for this harness, from the branch `{BUMP_BRANCH.format(row)}`,"
            " and its run of the Real Adapter Contract lane is the CI line. If none is open a"
            " week after this issue, that job is not running, or an earlier try left that"
            " branch behind; the guide says what to do."
        )
    body = _BODY.format(
        pins="\n".join(lines),
        moves="\n".join(f"- {move}" for move in moves),
        ci=ci,
        workflow=WORKFLOW_PATH,
    )
    return harness_title(row, root), body


def bumps(root: Path, issues: list[dict[str, Any]], heads: set[str]) -> list[tuple[str, int, str]]:
    """`(row, issue, branch)` of each `AUTO` row due an upgrade pull request.

    A row is due while the watch's own issue for the pins `root` holds is open and no
    pull request is open from the row's branch. So an issue closed by hand leaves the row
    out, an issue for an older pin does not count, and an open draft holds the row.
    """
    due = []
    for row in AUTO:
        title, branch = harness_title(row, root), BUMP_BRANCH.format(row)
        tracked = [
            issue["number"]
            for issue in issues
            if issue["state"] == "open"
            and issue["login"] == WATCH_LOGIN
            and issue["title"] == title
        ]
        if tracked and branch not in heads:
            due.append((row, tracked[0], branch))
    return due


def plan(title: str, issues: list[dict[str, Any]]) -> tuple[bool, list[int]]:
    """Whether to file `title` (never one filed before, open or closed), and the open
    issues to close: the watch's own under another title, never one a person filed
    and never the weekly smoke's (`SMOKE_MARK`), which shares the label."""
    file = bool(title) and all(issue["title"] != title for issue in issues)
    close = [
        issue["number"]
        for issue in issues
        if issue["state"] == "open"
        and issue["login"] == WATCH_LOGIN
        and issue["title"] != title
        and SMOKE_MARK not in issue["title"]
    ]
    return file, close


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", action="store_true", help="print each row, label and URLs")
    parser.add_argument("--row", default="node", help="the row to check")
    parser.add_argument("--root", type=Path, default=Path("."), help="the checkout with the pins")
    parser.add_argument("--index", action="append", type=Path, default=[], help="a release list")
    parser.add_argument("--issues", type=Path, help="the label's issues, one JSON object a line")
    parser.add_argument("--repo", default="kirodotdev/KiroCrew", help="for the pull request search")
    parser.add_argument("--now", type=datetime.fromisoformat, help="the clock, for tests")
    parser.add_argument("--body-out", type=Path)
    parser.add_argument("--close-out", type=Path)
    parser.add_argument("--bumps", action="store_true", help="print each row due an upgrade PR")
    parser.add_argument("--heads", type=Path, help="open pull requests' head branches, one a line")
    args = parser.parse_args(argv)
    if args.bumps and not (args.issues and args.heads):
        # Without the open pull requests' branches every tracked row would read as due.
        parser.error("--bumps needs --issues and --heads")
    if args.rows:
        for row, pins in ROWS.items():
            label = {"node": "kas-node-watch", "ec2-node": "ec2-node-watch"}.get(
                row, f"harness-watch-{row}"
            )
            urls = [pin.url or NPM + pin.package.replace("/", "%2f") for pin in pins]
            print(row, label, " ".join(urls), sep="\t")
        return 0
    try:
        docs = [json.loads(path.read_text(encoding="utf-8")) for path in args.index]
        issues = [json.loads(line) for line in args.issues.read_text("utf-8").splitlines()]
        if args.bumps:
            heads = set(args.heads.read_text("utf-8").split())
            for due_row in bumps(args.root, issues, heads):
                print(*due_row, sep="\t")
            return 0
        if args.row == "node":
            result = due(pinned_node((args.root / PIN_PATH).read_text(encoding="utf-8")), docs[0])
        elif args.row in _NODE_ROWS:
            result = due(read_pin(args.root, ROWS[args.row][0]), docs[0], args.row)
        else:
            now = args.now or datetime.now(timezone.utc)
            result = harness_due(args.row, args.root, docs, now, args.repo)
        file, close = plan(result[0] if result else "", issues)
    except (OSError, SyntaxError, ValueError, LookupError, TypeError, StopIteration) as exc:
        print(f"kas_node_watch: {exc}", file=sys.stderr)
        return 1
    args.close_out.write_text("".join(f"{number}\n" for number in close), encoding="utf-8")
    if result is not None:
        if file:
            args.body_out.write_text(result[1], encoding="utf-8")
        print(result[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
