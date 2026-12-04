#!/usr/bin/env python3
"""KAS Node watch: does nodejs.org have a newer Node than the KAS pin bundles?

`.github/workflows/kas-node-watch.yml` runs this weekly. The pinned Node is the
part of `KAS_PIN_VERSION` after `-node`, read from `kas_pin.py` with `ast`, never
by importing it. The newest release of the same major in nodejs.org's
`index.json` is compared as an integer tuple; a newer major does not count.

The same run checks each agent harness's pin, a row of `ROWS` each: behind when a
release published after the pin is `AGED_DAYS` old, or, for a list with no dates,
when its newest release is not the pin. Its title names the pin alone.

When the pin is behind, print the title of the issue that tracks it; write its
body too unless an issue under the row's label already has that title, and write
the numbers of the watch's own open issues with another title, for the workflow
to close. When the pin is current, print nothing. Both exit 0. A malformed pin,
release list or issue list exits 1.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

PIN_NAME = "KAS_PIN_VERSION"
PIN_PATH = "src/kiro_crew/acp/kas_pin.py"
WORKFLOW_PATH = ".github/workflows/kas-node-watch.yml"
#: The account the workflow's token files issues as. Only its issues are closed.
WATCH_LOGIN = "github-actions[bot]"
#: A release counts once it has been out this long, the wait Dependabot is given.
AGED_DAYS = 7
NPM = "https://registry.npmjs.org/"


class Pin(NamedTuple):
    """One watched pin. Two pins of one harness share a `row`.

    `key` is a top-level Python name, a JSON dependency, or `""` for a one-line file.
    `ci` is `bot` when Dependabot proposes the package and that pull request runs the
    Real Adapter Contract lane, `lane` when only the lane runs it, else `""`.
    `url` is the release list: `""` its npm entry, `github:<owner>/<repo>` its GitHub releases.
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

PINS: tuple[Pin, ...] = (
    Pin("node", "node", PIN_PATH, PIN_NAME, url="https://nodejs.org/dist/index.json"),
    Pin("claude", _CLAUDE, _ACP + "client_claude_session.py", "CLAUDE_ACP_TESTED_VERSION", "bot"),
    Pin("codex", "@agentclientprotocol/codex-acp", _TURN, "CODEX_ACP_TESTED_VERSION", "bot"),
    Pin("opencode", "opencode-ai", _LANE, "opencode-ai", "bot"),
    Pin("pi", "pi-acp", _TURN, "PI_ACP_TESTED_VERSION", "bot"),
    Pin("pi", _PI, _LANE, _PI, "bot"),
    Pin("goose", "aaif-goose/goose", _TURN, "GOOSE_TESTED_VERSION", "lane", _GOOSE),
    Pin("deepseek", "@deepseek-ai/dsh", _TURN, "DEEPSEEK_DSH_TESTED_VERSION", "bot"),
    Pin("copilot", "@github/copilot", _LAUNCH, "COPILOT_VERIFIED_VERSION"),
    Pin("strands", "@strands-agents/cli", _LAUNCH, "STRANDS_VERIFIED_VERSION", "bot"),
    # Its only pin is the tested line, so a release inside that line is not newer.
    Pin("mimocode", "@mimo-ai/cli", _ACP + "harness/mimocode.py", "_MIMOCODE_TESTED_VERSION"),
    Pin("antigravity", "antigravity-acp", _AGY, "ANTIGRAVITY_VERIFIED_VERSION", url=_REGISTRY),
    Pin("kiro-cli", "kiro-cli", "packaging/kiro-cli-version", "", url=_KIRO),
)
ROWS: dict[str, list[Pin]] = {}
for _pin in PINS:
    ROWS.setdefault(_pin.row, []).append(_pin)
#: Backend ids of a row not named for one: Kiro CLI's is `""`, and KAS relays through it.
BACKENDS = {"kiro-cli": ("", "kas")}

#: Files a bump moves beside the pins and, for a row the lane runs, the lane's own.
_MOVES = {
    "claude": ("packaging/acp-adapters/package.json",),
    "goose": ("test/real_adapters/goose.json", _ACP + "client_goose_session.py"),
    "deepseek": (_LAUNCH,),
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


def issue_title(pinned: str, newest: str) -> str:
    return f"KAS pin bundles Node {pinned}; Node {newest} is out"


def issue_body(pinned: str, newest: str) -> str:
    major = pinned.split(".", 1)[0]
    return (
        f"The KAS pin bundles Node {pinned}, and nodejs.org now lists Node {newest}"
        f" as the newest {major}.x release.\n"
        "\n"
        f"The pin is `{PIN_NAME}` in `{PIN_PATH}`; its `-node<N>` part is the"
        ' bundled Node. To move it, follow the "Node patch release" row of'
        ' "When to rebuild" in `packaging/kas-al2/README.md`.\n'
        "\n"
        "This watch closes this issue itself once the pin is current, or when a newer"
        f" {major}.x release supersedes it. Closing it by hand without moving the pin"
        f" keeps the watch quiet about Node {newest} until the next {major}.x release.\n"
        "\n"
        f"<sub>Filed by `{WORKFLOW_PATH}`.</sub>\n"
    )


def due(pin_source: str, index: object) -> tuple[str, str] | None:
    """`(title, body)` of the issue that tracks a pin behind its major, else None."""
    pinned = pinned_node(pin_source)
    newest = newest_of_major(index, parse_version(pinned)[0])
    if parse_version(newest) <= parse_version(pinned):
        return None
    return issue_title(pinned, newest), issue_body(pinned, newest)


def read_pin(root: Path, pin: Pin) -> str:
    """The value `pin` names, as its file under `root` holds it."""
    text = (root / pin.file).read_text(encoding="utf-8")
    value: object = text.strip()
    if pin.file.endswith(".json"):
        value = json.loads(text)["dependencies"][pin.key]
    elif pin.key:
        value = top_level(text, pin.key)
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
    if "agents" in doc:  # the ACP registry
        return str(next(a["version"] for a in doc["agents"] if a["id"] == pin.package))
    return str(doc["version"])  # the kiro-cli manifest


def newer_release(pinned: str, listed: dict[str, str] | str, cutoff: str) -> str:
    """The latest release published after `pinned` and by `cutoff`, else `""`.

    A plain release always counts; a prerelease counts for a prerelease pin with the
    same word after `-` (`rc`). A pin that names a line (`0.1`) owns every release
    of that line.
    """
    # shortcut: ordered by publish date, or by inequality for a list with no dates, so an
    # old-line patch after the pin, or a list that lags it, reads as newer; order by version.
    if isinstance(listed, str):
        return "" if listed == pinned else listed
    words = ("", pinned.partition("-")[2].split(".")[0])
    own = [v for v in listed if v == pinned or v.startswith(pinned + ".")]
    since = min((listed[v] for v in own), default="")
    newer = [
        v
        for v, at in listed.items()
        if v not in own and v.partition("-")[2].split(".")[0] in words and since < at <= cutoff
    ]
    return max(newer, key=listed.__getitem__, default="")


def harness_due(
    row: str, root: Path, docs: list[Any], now: datetime, repo: str
) -> tuple[str, str] | None:
    """`(title, body)` of the issue that tracks a harness row that is behind, else None."""
    pins = ROWS[row]
    cutoff = (now - timedelta(days=AGED_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    named, lines, behind = [], [], False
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
        named.append(pinned)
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
    ci = "No CI line; run the lane by hand." if kind else "No CI line, and no lane runs it."
    if kind == "bot":
        search = 'is:pr is:open author:app/dependabot in:title "{}"'
        links = " ".join(
            f"https://github.com/{repo}/pulls?q=" + quote(search.format(pin.package), safe="")
            for pin in pins
        )
        ci = (
            "CI line: a Dependabot pull request for the package runs the Real Adapter Contract"
            f" lane on the new release: {links} . When that search is empty there is no CI"
            " line; run the lane by hand."
        )
    body = _BODY.format(
        pins="\n".join(lines),
        moves="\n".join(f"- {move}" for move in moves),
        ci=ci,
        workflow=WORKFLOW_PATH,
    )
    return f"{row}: pinned {' and '.join(named)}, a newer release is out", body


def plan(title: str, issues: list[dict[str, Any]]) -> tuple[bool, list[int]]:
    """Whether to file `title` (never one filed before, open or closed), and the open
    issues to close: the watch's own under another title, never one a person filed."""
    file = bool(title) and all(issue["title"] != title for issue in issues)
    close = [
        issue["number"]
        for issue in issues
        if issue["state"] == "open" and issue["login"] == WATCH_LOGIN and issue["title"] != title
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
    args = parser.parse_args(argv)
    if args.rows:
        for row, pins in ROWS.items():
            label = "kas-node-watch" if row == "node" else f"harness-watch-{row}"
            urls = [pin.url or NPM + pin.package.replace("/", "%2f") for pin in pins]
            print(row, label, " ".join(urls), sep="\t")
        return 0
    try:
        docs = [json.loads(path.read_text(encoding="utf-8")) for path in args.index]
        issues = [json.loads(line) for line in args.issues.read_text("utf-8").splitlines()]
        if args.row == "node":
            result = due((args.root / PIN_PATH).read_text(encoding="utf-8"), docs[0])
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
