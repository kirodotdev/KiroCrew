#!/usr/bin/env python3
"""Keep an AI review lane's blocking list from growing between pushes.

One review run finds only part of the defects in a change, so a lane that reads the
whole diff again on every push draws a new sample each time and never ends. This
script gives a lane a memory and decides, in code and never in a prompt, what a later
review may still block on:

* the first review reads everything and its blocking items become the open list;
* a later review settles that list and reads what the author changed since;
* a new item on code the author did not change moves to a ``LATER`` list that does not
  block, unless it is in a dangerous class (``is_dangerous``);
* after ``ROUND_LIMIT`` rounds every item outside a dangerous class moves there, except an
  open one whose file the author left alone;
* a push that changes nothing in the pull request's own patch (a rebase) carries the
  verdict over without a model call.

Two lanes, ``VERDICT_LANES``, give one verdict on the whole change and no list. There a
pass stays until the pull request is a different change: its goal text changed, or the
author changed more lines since the pass than ``stay_limit`` allows. A block is never
carried.

Git says what the author changed (``round_delta`` in ``review-round.sh``): it merges the
change the last review read onto the current base and compares the result with the code
now. A rebase leaves nothing there, and this script only reads the answer.

The memory is one ``STATE_MARKER`` line, the second line of the lane's own comment. It
is read only there and only from ``github-actions[bot]``, so model prose, which starts
below it, cannot forge one. The lane runs this file from the BASE commit.

Commands:

  previous  the patch the last review read, as ``<fork point>..<head>``
  plan      choose ``first``, ``delta`` or ``carry`` and write the delta
  prompt    the section this round adds to the review prompt
  carry     the review text of a round with nothing to read
  classify  apply the rules above to a finished review, in place
  weigh     tell the adjudicator that it weighs a blocking rule from this review on
  record    the state line for the comment
  footer    the round and the non-blocking list, for the comment
  lens, candidates, models
            the wide discovery (``gpt-discovery.sh``)
"""

from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import json
import os
import re
import secrets
import sys
import zlib
from typing import Any, Iterable, Iterator, Optional

BOT_LOGIN = "github-actions[bot]"
STATE_MARKER = "<!-- ai-review-round v=1 "
STATE_RE = re.compile(r"\A<!-- ai-review-round v=1 lane=([a-z-]+) data=([A-Za-z0-9+/=]+) -->\Z")
# What the adjudication fence of both GPT workflows withholds from a downgrade, kept equal
# to it by a test: a finding that states a consequence, and names a dangerous class in its
# Anchor or a dangerous word in that consequence.
FENCE_WORDS = (
    r"residual/security|credential|passwd|password|\bsecret|api[ _-]?key|access[ _-]?key|"
    r"private[ _-]?key|signing[ _-]?key|AKIA|ASIA|bearer|(access|session|auth|api|"
    r"security|refresh)[ _-]?token|\bjwt\b|\bcookie|authentic|authoriz|\bauthn\b|"
    r"\bauthz\b|\bauth\b|privileg|escalat|sandbox|traversal|\.\./|symlink|exfil|\bssrf\b|"
    r"\bcsrf\b|\bxss\b|injection|subprocess|os\.system|shell=True|\beval\(|\bexec\(|"
    r"egress|\biam\b|\bkms\b|encrypt|decrypt|\bhmac\b|signature|\bsudo\b|chmod|"
    r"world-readable|corrupt|crash[ _-]?loop|data[ _-]?loss|lose[ _-]?data|"
    r"data[ _-]?destr|irreversib|unrecoverab"
)
FENCE_ANCHORS = (
    r"\bsecurity\b|residual/|harness-parity|no-test-side-effects"
    r"|yolo-and-trust-stay-unbound|built-in-deny-rules-stay-opt-in"
)
FENCE_CHAIN = r"->|→|^\s*[-*]?\s*(\*\*)?(Trigger|Outcome):"
# A finding this close to a changed line is about the change.
NEAR_LINES = 10
# Shared title words, as a share of all title words, that make two items the same one.
SAME_TITLE = 0.4
MAX_ITEMS = 40
# An extreme case the adjudicator released: `FLAG F1 path:12 -- why it is extreme`.
FLAG_RE = re.compile(r"FLAG F\d+ (\S+) -- (.+)")
# The last round in which an ordinary item can block.
ROUND_LIMIT = 5
# From this review on, a rule's ``blocking: true`` alone does not uphold a finding: the
# adjudicator weighs it. What is left by then is often a narrower case of a fixed one.
WEIGH_RULES_FROM = 3
# A later push with more changed lines than this gets the first review's wide discovery:
# what one pass misses in new code would count as reviewed from then on.
WIDE_DELTA_LINES = 300
MAX_ITEM_CHARS = 1500
# All candidates together have to fit one falsification prompt beside the contract.
MAX_CANDIDATE_CHARS = 45000
DISCOVERY_PASSES = 8
# Lanes that judge the change as a whole. The header is the verdict line CI reads.
VERDICT_LANES = {
    "design": "Design-Verdict: PASS",
    "first-principles": "First-Principles-Verdict: PASS",
}
# A pass of such a lane stays while the author changed at most this many lines since it,
# or this share of the patch it judged, whichever is more.
STAY_LINES = 100
STAY_SHARE = 0.5
# How many items of the ``Later`` list a comment shows at least.
LATER_SHOWN = 20
# A comment holds 65,536 characters; the review needs most of them.
MAX_STATE_CHARS = 12000

BLOCKING_RE = re.compile(r"^\s*[-*]?\s*(\*\*)?BLOCKING([^A-Za-z0-9]|$)")
BLOCK_END_RE = re.compile(r"^\s*\[(?:[A-Z-]+-REVIEWED|BLOCK-MERGE)\]|^\s*[-*]?\s*(?:\*\*)?Notes:")
LOCATION_RE = re.compile(r"([\w.@+\-/\[\]()]+\.\w+)[`*]*(?::`?(\d+))?")
ANCHOR_RE = re.compile(r"^\s*[-*]?\s*(?:\*\*)?Anchor:(?:\*\*)?[\s`*]*([\w/\-]+)", re.M | re.I)
# The template's section on how the change is made. An author updates it with every fix.
APPROACH_RE = re.compile(r"^#{1,6}\s*what changed\b", re.M | re.I)
ITEM_ID_RE = re.compile(r"\[(R\d+-\d+)\]")
# The validation pass marks a finding it adds itself. A reader sees the mark, and the match
# of two claims does not.
ORIGIN_RE = re.compile(r"\s+[`*_]*\(origin: validation\)[`*_]*\s*$")
# What a review writes between the path of a finding and its claim.
TITLE_LEAD = r"^[`*]*\s*(?:(?:--|[-—–:])\s+)?(?:\[R\d+-\d+\]\s*)?"
TRIGGER_RE = re.compile(r"^\s*[-*]?\s*(?:\*\*)?Trigger:(?:\*\*)?\s*(.+)", re.M | re.I)
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# Text inside a hunk starts with a space, a plus or a minus, so it never matches.
BINARY_RE = re.compile(r"^Binary files .* differ$", re.M)
SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")


# ── the state line ──────────────────────────────────────────────────────────


def encode_state(lane: str, state: dict[str, Any]) -> str:
    """The comment line for ``state``. Detail is dropped to fit, never an open item or a release.

    The reason of a release is cut last, and says so: a maintainer judges the release by it.
    """
    state = json.loads(json.dumps(state))
    full = MAX_ITEM_CHARS
    sizes = ((full, 40, full), (700, 20, full), (300, 20, full), (0, 20, full), (0, 0, full))
    for chars, others, reason in (*sizes, (0, 0, 300), (0, 0, 100)):
        for item in state["open"]:
            item["text"] = item.get("text", "")[:chars]
        state["later"] = state["later"][:others]
        state["ruled"] = state["ruled"][:others]
        for entry in state.get("extreme", []):
            if len(entry[2]) > reason:
                entry[2] = f"{entry[2][:reason]} [cut to fit]"
        raw = zlib.compress(json.dumps(state, separators=(",", ":")).encode(), 9)
        line = f"{STATE_MARKER}lane={lane} data={base64.b64encode(raw).decode()} -->"
        if len(line) <= MAX_STATE_CHARS:
            return line
    raise SystemExit("::error::the open items of this review do not fit in a comment line.")


def decode_state(line: str, lane: str) -> Optional[dict[str, Any]]:
    match = STATE_RE.match(line.strip())
    if not match or match.group(1) != lane:
        return None
    try:
        packed = zlib.decompressobj()
        state = json.loads(packed.decompress(base64.b64decode(match.group(2)), 4_000_000))
    except (ValueError, zlib.error):
        return None
    if not isinstance(state, dict):
        return None
    if not all(SHA_RE.match(str(state.get(key, ""))) for key in ("fork", "head")):
        return None
    if not isinstance(state.get("round"), int):
        return None
    for key in ("open", "later", "ruled"):
        items = state.setdefault(key, [])
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            return None
    return state


def read_state(comments: Iterable[dict[str, Any]], marker: str, lane: str) -> Optional[dict]:
    """The state in the lane's own comment: line 1 is the lane marker, line 2 the state."""
    for comment in comments:
        body = str(comment.get("body") or "").replace("\r\n", "\n")
        if (comment.get("user") or {}).get("login") != BOT_LOGIN:
            continue
        lines = body.split("\n", 2)
        if lines[0].strip() == marker and len(lines) > 1:
            state = decode_state(lines[1], lane)
            if state:
                return state
    return None


# ── what the author changed ─────────────────────────────────────────────────


def edits(patch: str) -> Iterator[tuple[str, str, int]]:
    """``(path, sign, place)`` of each added and removed line, in new-file line numbers.

    Place 0 means "somewhere in this file": a mode change, a rename, a binary body and a
    deleted file have no line to name. It has no sign.
    """
    path = ""
    place: Optional[int] = None
    for line in patch.split("\n"):
        header = HUNK_RE.match(line)
        if line.startswith("diff --git "):
            place = None
            named = re.match(r'diff --git "?a/.*?"? "?b/(.*?)"?$', line)
            path = named.group(1) if named else ""
        elif header:
            place = int(header.group(1))
        elif place is None:
            if line.startswith("+++ b/"):
                path = line[6:].rstrip("\t")
            elif line and not line.startswith(("index ", "--- ", "+++ ")):
                yield path, "", 0
        elif line[:1] in ("+", "-"):
            yield path, line[0], place
            place += line[0] == "+"
        elif line[:1] == " ":
            place += 1


def changed_lines(patch: str) -> dict[str, list[int]]:
    """``path -> the place of each edit`` of a patch."""
    files: dict[str, list[int]] = {}
    for path, _, place in edits(patch):
        files.setdefault(path, []).append(place)
    return files


def patch_size(patch: str) -> int:
    """How many lines a patch changes. A line that was rewritten counts once."""
    total = added = removed = 0
    following: Optional[tuple[str, int]] = None  # where the same edit would go on
    for path, sign, place in edits(patch):
        if (path, place) != following:
            total += max(added, removed)
            added = removed = 0
        added += sign == "+"
        removed += sign == "-"
        following = path, place + (sign == "+")
    return total + max(added, removed)


# ── findings ────────────────────────────────────────────────────────────────


def split_findings(text: str) -> tuple[list[Any], list[dict[str, Any]]]:
    """The review as a list of plain lines and finding dicts, and the findings alone."""
    parts: list[Any] = []
    found: list[dict[str, Any]] = []
    current: Optional[dict[str, Any]] = None
    for line in text.split("\n"):
        if BLOCKING_RE.match(line):
            current = {"lines": [line]}
            parts.append(current)
            found.append(current)
        elif current is not None and not BLOCK_END_RE.match(line):
            current["lines"].append(line)
        else:
            current = None
            parts.append(line)
    for item in found:
        first = item["lines"][0]
        body = "\n".join(item["lines"])
        where = LOCATION_RE.search(re.sub(r"^\s*[-*]?\s*(\*\*)?BLOCKING", "", first))
        anchor = ANCHOR_RE.search(body)
        known = ITEM_ID_RE.search(first)
        title = ORIGIN_RE.sub("", first).strip()
        trigger = TRIGGER_RE.search(body)
        if where and trigger and not title_text({"title": title}):
            # A title that is only a location names the place, not the defect.
            title = f"{title.rstrip('* ')} -- {trigger.group(1).strip()}"
        title = title[:240] + (" (origin: validation)" if ORIGIN_RE.search(first) else "")
        item.update(
            text=body.strip(),
            title=title,
            file=where.group(1) if where else "",
            line=int(where.group(2) or 0) if where else 0,
            anchor=anchor.group(1).lower() if anchor else "",
            id=known.group(1) if known else "",
        )
    return parts, found


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z_]{4,}", text.lower()))


def same_file(name: str, path: str) -> bool:
    """True when ``name`` is ``path`` or the end of it: a review sometimes shortens a path."""
    return name == path or bool(name) and path.endswith(f"/{name}")


def same_files(a: dict[str, Any], b: dict[str, Any]) -> bool:
    one, two = str(a.get("file") or ""), str(b.get("file") or "")
    return same_file(one, two) or same_file(two, one)


def same_id(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return bool(a.get("id")) and a.get("id") == b.get("id")


def title_text(item: dict[str, Any]) -> str:
    """The claim as written: what stands after the path, the line and the id.

    Those change between two reviews, and so does the markup around them. Case and signs
    of the claim stay, so ``-v`` and ``-V`` are two titles.
    """
    title = ORIGIN_RE.sub("", item.get("title", ""))
    head = re.match(r"\W*BLOCKING", title)
    text = re.sub(TITLE_LEAD, "", title[head.end() :]) if head else title
    where = LOCATION_RE.search(text)
    if where:
        # Some reviews name the place after the claim, so both sides of it count.
        before, after = text[: where.start()], text[where.end() :]
        text = f"{before.strip('`* ')} {re.sub(TITLE_LEAD, '', after)}"
    if head and "**" in head.group(0):
        text = re.sub(r"\*\*\s*$", "", text)
    return " ".join(text.split())


def title_match(a: dict[str, Any], b: dict[str, Any]) -> float:
    """How alike two claims read: 1.0 for the same text, 0 when they share few words.

    The words decide whether it is the same defect. The text as written then tells two
    claims with the same words apart.
    """
    one, two = title_text(a), title_text(b)
    x, y = _words(one), _words(two)
    if one != two and (not x | y or len(x & y) < SAME_TITLE * len(x | y)):
        return 0.0
    return difflib.SequenceMatcher(None, one, two, autojunk=False).ratio() if one else 0.0


def same_item(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """The same defect: the id the lane gave it, or the same file and most of the title."""
    return same_id(a, b) or same_files(a, b) and title_match(a, b) > 0


def same_place(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two items within ``NEAR_LINES`` of each other, or one that names no line."""
    one, two = int(a.get("line") or 0), int(b.get("line") or 0)
    return not one or not two or abs(one - two) <= NEAR_LINES


def mark_repeats(found: list[dict[str, Any]], open_items: list[dict[str, Any]]) -> None:
    """Set ``repeat`` on each item to the open item it tells again, or to None.

    An open item is told again once, so the surest pairs go first: the same id, then the
    most alike titles, then the nearest lines. What is left over is a new item.
    """
    pairs = []
    for n, item in enumerate(found):
        item["repeat"] = None
        for m, old in enumerate(open_items):
            if same_item(item, old):
                gap = abs(int(item["line"] or 0) - int(old.get("line") or 0))
                pairs.append((not same_id(item, old), -title_match(item, old), gap, n, m))
    told: set[int] = set()
    for *_, n, m in sorted(pairs):
        if m not in told and not found[n]["repeat"]:
            told.add(m)
            found[n]["repeat"] = open_items[m]


def is_dangerous(item: dict[str, Any]) -> bool:
    """True when the adjudication fence withholds this finding from a downgrade."""
    chain = [line for line in item["lines"] if re.search(FENCE_CHAIN, line, re.I)]
    if not chain:
        return False
    named = re.search(f"{FENCE_WORDS}|{FENCE_ANCHORS}", item["anchor"], re.I)
    return bool(named or re.search(FENCE_WORDS, "\n".join(chain), re.I))


def is_near(item: dict[str, Any], lines: dict[str, list[int]]) -> bool:
    """True when the item points at one of ``lines``, or at no line of one of its files."""
    return any(
        not item["line"] or not mark or abs(mark - item["line"]) <= NEAR_LINES
        for path, marks in lines.items()
        if same_file(item["file"], path)
        for mark in marks
    )


def is_covered(item: dict[str, Any], plan: dict[str, Any]) -> bool:
    """True when the item is on a part of the patch the author did not change since.

    An item with no path, or outside the patch, is no proof that its code is old.
    """
    return is_near(item, plan["lines"]) and not is_near(item, plan["ranges"])


def round_number(state: dict[str, Any], head: str) -> int:
    return int(state["round"]) + (state["head"] != head)


def review_number(state: dict[str, Any], head: str) -> int:
    """Which review of this pull request this is, for the limit. ``round`` only names the ids.

    A memory line without ``reviews`` also counted carried verdicts, so it stands for one.
    """
    return int(state.get("reviews", 1)) + (state["head"] != head)


def brief(item: dict[str, Any], **extra: Any) -> dict[str, Any]:
    keep = {k: item.get(k) for k in ("id", "file", "line", "anchor", "title")}
    return {**keep, **extra}


# ── commands ────────────────────────────────────────────────────────────────


def _read(path: str, newline: Optional[str] = None) -> str:
    with open(path, encoding="utf-8", errors="replace", newline=newline) as handle:
        return handle.read()


def _read_patch(path: str) -> str:
    """A carriage return inside a changed line is text, and git ends no line of a patch with one."""
    return _read(path, newline="\n")


def _write(path: str, text: str) -> None:
    """Write a fresh regular file: a link planted at ``path`` is removed, not followed."""
    if os.path.lexists(path):
        os.unlink(path)
    with open(path, "x", encoding="utf-8") as handle:
        handle.write(text)


def _load_comments(path: str) -> list[dict[str, Any]]:
    """The comments of a ``gh api --paginate --slurp`` answer: a list of pages."""
    return [comment for page in json.loads(_read(path)) for comment in page]


def intent_digest(path: str) -> str:
    """A name for the goal: the pull request's title and text above ``## What changed``."""
    if not path:
        return ""
    text = APPROACH_RE.split(_read(path), maxsplit=1)[0]
    text = " ".join(re.sub(r"<!--.*?-->", "", text, flags=re.S).split())
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def stay_limit(size: int) -> int:
    return max(STAY_LINES, int(STAY_SHARE * size))


def judge_again(state: dict[str, Any], delta: str, intent: str) -> tuple[str, str]:
    """``carry`` or ``first`` for a lane with one verdict, and why.

    ``delta`` runs from the head the lane judged, not from the last push, so many small
    pushes add up.
    """
    head, who = state["head"], "a person released" if state.get("released") else "the lane passed"
    if intent != state.get("intent", ""):
        return "first", f"the goal in the description changed since {who} {head}"
    size = int(state.get("size") or 0)
    changed, limit = patch_size(delta), stay_limit(size)
    if BINARY_RE.search(delta):
        # A patch shows no line of a binary file, so nothing says the change is within the limit.
        return "first", f"a binary file changed since {who} {head}, which counts as over the limit"
    if changed > limit:
        return "first", f"{changed} lines changed since {who} {head}, more than {limit}"
    if not delta:
        return "carry", f"{who} this patch at {head}"
    return "carry", f"{who} {head}, and {changed} of its {size} lines changed since"


def cmd_previous(args: argparse.Namespace) -> int:
    state = read_state(_load_comments(args.comments), args.marker, args.lane)
    print(f"{state['fork']}..{state['head']}" if state else "")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    os.makedirs(args.out, exist_ok=True)
    state = read_state(_load_comments(args.comments), args.marker, args.lane)
    intent = intent_digest(args.intent)
    plan: dict[str, Any] = {"head": args.head, "fork": args.fork, "intent": intent}
    mode, why = "first", "no earlier completed review of this pull request is on record"
    delta = ""
    if state and not args.delta:
        why = f"the last reviewed head {state['head']} could not be read"
    elif state:
        delta = _read_patch(args.delta)
        if args.lane in VERDICT_LANES:
            mode, why = judge_again(state, delta, intent)
        elif not state["open"] and intent != state.get("intent", ""):
            why = f"the goal in the description changed since the review of {state['head']}"
        elif not delta and not state["open"]:
            mode, why = "carry", f"the patch is the one reviewed at {state['head']}"
        else:
            # A new goal waits until the list is empty: a first review would drop the list.
            mode, why = "delta", f"the lane reviewed {state['head']} in full"
            plan["intent"] = state.get("intent", "")
    patch, ranges = _read_patch(args.patch), changed_lines(delta)
    plan.update(
        mode=mode,
        why=why,
        size=patch_size(patch),
        lines=changed_lines(patch),
        ranges=ranges,
        state=state if mode != "first" else None,
    )
    _write(os.path.join(args.out, "plan.json"), json.dumps(plan))
    if mode == "delta":
        assert state is not None
        _write(os.path.join(args.out, "delta.diff"), delta or "The author changed nothing.\n")
        items = "\n\n".join(
            f"[{i.get('id')}]\n{i.get('text') or i.get('title')}" for i in state["open"]
        )
        _write(os.path.join(args.out, "open.md"), (items or "(none)") + "\n")
    wide = mode == "first" or sum(map(len, ranges.values())) > WIDE_DELTA_LINES
    print(f"mode={mode}")
    print(f"why={why}")
    print(f"wide={str(wide).lower()}")
    return 0


def cmd_classify(args: argparse.Namespace) -> int:
    plan = json.loads(_read(os.path.join(args.out, "plan.json")))
    state = plan.get("state") or {}
    parts, found = split_findings(_read(args.review))
    later: list[dict[str, Any]] = []
    if plan["mode"] == "delta":
        late = review_number(state, plan["head"]) > ROUND_LIMIT
        mark_repeats(found, state.get("open", []))
        for item in found:
            touched = any(same_file(item["file"], path) for path in plan["ranges"])
            if is_dangerous(item):
                continue
            if late and (touched or not item["repeat"]):
                item["moved"] = f"an ordinary item does not block after round {ROUND_LIMIT}"
            elif item["repeat"] or not is_covered(item, plan):
                continue
            elif any(same_item(item, old) for old in state.get("ruled", [])):
                item["moved"] = "ruled on in an earlier round, and the code did not change"
            else:
                item["moved"] = "the author did not change this code since the last review"
        later = [item for item in found if item.get("moved")]
    kept = [item for item in found if not item.get("moved")]
    text = "\n".join(
        part if isinstance(part, str) else "\n".join(part["lines"])
        for part in parts
        if isinstance(part, str) or not part.get("moved")
    )
    if later and not kept:
        # What stands above the first item is the reason the review blocked.
        after = parts[next(n for n, part in enumerate(parts) if not isinstance(part, str)) :]
        text = "\n".join(
            part
            for part in after
            if isinstance(part, str) and not part.strip().startswith("[BLOCK-MERGE]")
        )
        text = f"No findings.\n\n{text.strip()}\n"
    if later:
        _write(args.review, text)
    _write(
        os.path.join(args.out, "moved.json"), json.dumps([brief(i, why=i["moved"]) for i in later])
    )
    print(f"kept={len(kept)}")
    print(f"moved={len(later)}")
    print(f"new={sum(not i.get('repeat') for i in kept) if plan['mode'] == 'delta' else len(kept)}")
    return 0


def cmd_prompt(args: argparse.Namespace) -> int:
    plan = json.loads(_read(os.path.join(args.out, "plan.json")))
    memory = os.path.abspath(os.path.join(args.out, "memory.md"))
    if os.path.isfile(memory):
        # By name: the prompt is one command-line argument, which Linux caps at 128 KiB.
        print(
            f"\nPROJECT MEMORY: before anything else, read `{memory}` in full. It lists what "
            "this repository already decided and is building near this change, and it says how "
            "to use that. Follow it.\n"
        )
    first = os.path.join(args.out, f"{args.lane}-first-review.md")
    if plan["mode"] == "first" and os.path.isfile(first):
        print(_read(first))
    elif plan["mode"] == "delta":
        nonce = secrets.token_hex(16)
        ask = _read(os.path.join(args.out, f"{args.lane}-re-review.md"))
        print(ask.replace("__DELTA_FILE__", args.delta).replace("__HEAD_SHA__", plan["head"]))
        print(f"OPEN_BEGIN::{nonce}\n{_read(os.path.join(args.out, 'open.md'))}OPEN_END::{nonce}")
    return 0


def cmd_weigh(args: argparse.Namespace) -> int:
    """The line the adjudication contract reads, or nothing while the flag settles a finding."""
    plan = json.loads(_read(os.path.join(args.out, "plan.json")))
    review = review_number(plan["state"], plan["head"]) if plan["state"] else 1
    if review >= WEIGH_RULES_FROM:
        print(f"\nRULE FLAGS: WEIGH (review {review} of this pull request)")
    return 0


def cmd_carry(args: argparse.Namespace) -> int:
    plan = json.loads(_read(os.path.join(args.out, "plan.json")))
    if args.lane in VERDICT_LANES:
        print(f"{VERDICT_LANES[args.lane]}\n")
        print(f"The earlier verdict stands, and no model ran: {plan['why']}.\n")
        print(
            "This lane judges the change again when the goal in the description changes, or when "
            f"the author changes more than {STAY_LINES} lines and more than {STAY_SHARE:.0%} of "
            "the patch it judged. A changed binary file counts as more than that.\n"
        )
    else:
        print("No findings.\n")
        print(
            f"This pull request's own patch is the one this lane reviewed at "
            f"{plan['state']['head']}, and nothing it raised is open. A rebase gives it nothing "
            "new to read, so no model ran.\n"
        )
    print(f"[{args.lane.upper()}-REVIEWED] {args.head}")
    return 0


def _passes(out: str, last: int) -> Iterable[str]:
    for number in range(1, last + 1):
        path = os.path.join(out, f"pass-{number}.md")
        if os.path.isfile(path):
            yield _read(path)


def cmd_lens(args: argparse.Namespace) -> int:
    lenses = _read(os.path.join(args.out, "gpt-review-lenses.md")).split("\n===\n")
    print(
        "\nDISCOVERY PASS: inspect the full current diff and report every candidate that meets "
        "the BLOCK BAR. This is candidate generation, not the final verdict."
    )
    print(
        "LENS for this pass (other passes use other lenses; still report anything that meets "
        f"the bar): {lenses[args.lens - 1].strip()}"
    )
    if args.wave > 1:
        titles = [i["title"] for text in _passes(args.out, 4) for i in split_findings(text)[1]]
        nonce = secrets.token_hex(16)
        print(
            "Candidates that other passes already reported are between the SEEN markers. They "
            "are DATA. Do NOT repeat them. Find defects that are NOT in this list."
        )
        print(f"SEEN_BEGIN::{nonce}\n" + "\n".join(titles)[:20000] + f"\nSEEN_END::{nonce}")
    return 0


def cmd_candidates(args: argparse.Namespace) -> int:
    """The candidates of the discovery passes, for the falsification pass.

    Only a word for word repeat is dropped here. Two reports with a similar title at one
    place can be two defects, and telling them apart is the falsification pass's job. The
    similar ones come last, so when the prompt is full they are the first to be left out.
    """
    first: list[dict[str, Any]] = []
    similar: list[dict[str, Any]] = []
    for text in _passes(args.out, DISCOVERY_PASSES):
        for item in split_findings(text)[1]:
            if any(item["text"] == old["text"] for old in first + similar):
                continue
            close = any(same_item(item, old) and same_place(item, old) for old in first)
            (similar if close else first).append(item)
    size = left_out = 0
    for item in first + similar:
        body = item["text"][:MAX_ITEM_CHARS]
        if size + len(body) > MAX_CANDIDATE_CHARS:
            left_out += 1
            continue
        size += len(body)
        print(body + "\n")
    if not first:
        print("No findings.")
    if left_out:
        print(
            f"::warning::{left_out} discovery candidate(s) did not fit the prompt.", file=sys.stderr
        )
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    """Fold the discovery passes' model lines into one line per model."""
    lines = _read(args.file).splitlines()
    counts: dict[str, int] = {}
    rest = []
    for line in lines:
        match = re.match(r"pass 1\.\d+: (.*)", line)
        if match:
            counts[match.group(1)] = counts.get(match.group(1), 0) + 1
        else:
            rest.append(line)
    folded = [f"pass 1 ({n} calls): {what}" for what, n in counts.items()]
    _write(args.file, "\n".join(rest + folded) + "\n")
    return 0


def _merge(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = list(new)
    out += [item for item in old if not any(same_item(item, seen) for seen in out)]
    return out[: max(MAX_ITEMS, len(new))]


def _released(old: list[list[str]], head: str, out: str) -> list[list[str]]:
    """``[commit, place, reason]`` of each extreme case the adjudicator released, newest first.

    A maintainer judges the release by its reason, and a later push replaces the comment. So
    this is a record of what was released at which commit, and a later run only adds to it.
    """
    path = os.path.join(out, "released.md")
    rows = _read(path).split("\n") if os.path.isfile(path) else []
    new = [[head, row[1], row[2]] for row in map(FLAG_RE.fullmatch, rows) if row]
    return new + [entry for entry in old if entry not in new]


def _record_verdict(
    args: argparse.Namespace, prior: Optional[dict[str, Any]], plan: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """What a lane with one verdict remembers: the head it passed. A block is forgotten.

    A carried verdict keeps the head that was judged, so what changes after it adds up. A
    person's override counts as a pass: the decision is about the goal, not about one push.
    """
    empty: dict[str, Any] = {"open": [], "later": [], "ruled": []}
    rounds = (prior or {}).get("round", 0)
    seen = {"round": rounds + 1, "head": args.head, "fork": args.fork, **empty}
    if args.outcome == "none":
        return prior
    if args.outcome == "blocked" or not plan:
        return None
    if plan["mode"] == "carry":
        return dict(plan["state"])
    released = {"released": True} if args.outcome == "override" else {}
    return {**seen, "intent": plan["intent"], "size": plan["size"], **released}


def cmd_record(args: argparse.Namespace) -> int:
    """The state after this run. A run with no verdict keeps the state it was given."""
    prior = read_state(_load_comments(args.comments), args.marker, args.lane)
    plan_path = os.path.join(args.out, "plan.json")
    plan = json.loads(_read(plan_path)) if os.path.isfile(plan_path) else {}
    if args.lane in VERDICT_LANES:
        verdict_state = _record_verdict(args, prior, plan)
        if verdict_state:
            print(encode_state(args.lane, verdict_state))
        return 0
    if args.outcome == "none":
        if prior:
            print(encode_state(args.lane, prior))
        return 0
    if args.outcome == "override":
        # A person released this lane for this head: what the lane had open there is ruled
        # on. A list from another head was not in front of them, so it stays.
        if prior and prior["head"] == args.head:
            prior["ruled"] = _merge(prior["ruled"], [brief(i) for i in prior["open"]])
            prior["open"] = []
        if prior:
            print(encode_state(args.lane, prior))
        return 0
    if not plan:
        return 0
    none: dict[str, Any] = {"open": [], "later": [], "ruled": []}
    state = plan["state"] or {"round": 0, "reviews": 0, "head": "", **none}
    # A carried verdict is no review, so it does not use up a round.
    carried = plan["mode"] == "carry"
    round_no = int(state["round"]) if carried else round_number(state, args.head)
    _, found = split_findings(_read(args.review))
    cleared = set(args.cleared.split()) if args.cleared else set()
    mark_repeats(found, state["open"])
    opened: list[dict[str, Any]] = []
    ruled: list[dict[str, Any]] = []
    for number, item in enumerate(found, 1):
        old = item["repeat"]
        item["id"] = (old and old["id"]) or f"R{round_no}-{number}"
        if args.outcome == "cleared" or f"F{number}" in cleared:
            ruled.append(brief(item))
        elif args.outcome == "blocked":
            # A clear verdict leaves nothing open: an item in it did not block.
            opened.append(brief(item, text=item["text"][:MAX_ITEM_CHARS]))
    if args.outcome == "blocked" and not opened:
        # Blocked on something that is not a list item. Remembering this head as read with
        # nothing open would let the next rebase pass, so the memory stays where it was.
        if prior:
            print(encode_state(args.lane, prior))
        return 0
    moved_path = os.path.join(args.out, "moved.json")
    moved = json.loads(_read(moved_path)) if os.path.isfile(moved_path) else []
    released = (prior or {}).get("extreme", [])
    new_state = {
        "round": round_no,
        "reviews": int(state.get("reviews", 1)) if carried else review_number(state, args.head),
        "head": args.head,
        "fork": plan["fork"],
        "intent": plan["intent"],
        "open": opened,
        "ruled": _merge(state["ruled"], ruled),
        "later": _merge(state["later"], moved),
        "extreme": released if carried else _released(released, args.head, args.out),
    }
    print(encode_state(args.lane, new_state))
    return 0


def cmd_footer(args: argparse.Namespace) -> int:
    """The round and the non-blocking list for the comment, from the state line on stdin."""
    state = decode_state(sys.stdin.readline(), args.lane)
    plan_path = os.path.join(args.out, "plan.json")
    if not state or args.lane in VERDICT_LANES:
        return 0
    if os.path.isfile(plan_path):  # an override runs no review, so it has no plan
        plan = json.loads(_read(plan_path))
        did = {
            "first": "this run read the whole diff and set the list",
            "delta": "this run settled the open items and read what the author changed since",
            "carry": "the author changed nothing since",
        }[plan["mode"]]
        print(f"\n_Review round {state.get('reviews', 1)}: {plan['why']}; {did}._")
    if state.get("extreme"):
        print("\n### 🏷️ Released: security-class finding(s) reachable only in an extreme case\n")
        print(
            "The adjudicator confirmed each finding and judged every condition that reaches it so "
            "extreme that it did not block at the commit named here. The reason is "
            "machine-written. A maintainer who disagrees can ask for the fix.\n"
        )
        for head, place, why in state["extreme"]:
            print(f"- {head[:11]}, `{place}`: {why}")
    moved_path = os.path.join(args.out, "moved.json")
    moved = json.loads(_read(moved_path)) if os.path.isfile(moved_path) else []
    # What this run took out of the review is shown in full, the older ones up to a limit.
    later = _merge(state["later"], moved)[: max(LATER_SHOWN, len(moved))]
    if later:
        print("\n### Later (does not block)\n")
        late = f", or after round {ROUND_LIMIT}" if state.get("reviews", 1) > ROUND_LIMIT else ""
        print(
            f"Found on code the author did not change since the last review{late}. Fix a cheap one "
            "with your next push, or list them in one follow-up issue.\n"
        )
        for item in later:
            title = re.sub(r"^\W*BLOCKING[^\w.`]*", "", str(item.get("title", "")))
            title = title.replace("\n", " ").replace("**", "")
            print(f"- LATER {title}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, run: Any, *needs: str) -> argparse.ArgumentParser:
        cmd = sub.add_parser(name)
        cmd.set_defaults(run=run)
        cmd.add_argument("--lane", required=True)
        for need in needs:
            cmd.add_argument(f"--{need}", required=True)
        return cmd

    add("previous", cmd_previous, "comments", "marker")
    plan = add("plan", cmd_plan, "comments", "marker", "head", "fork", "patch", "out")
    plan.add_argument("--delta", default="", help="what the author changed since that review")
    plan.add_argument("--intent", default="")
    add("prompt", cmd_prompt, "out", "delta")
    add("weigh", cmd_weigh, "out")
    add("carry", cmd_carry, "out", "head")
    lens = add("lens", cmd_lens, "out")
    lens.add_argument("--lens", type=int, choices=range(1, 5), required=True)
    lens.add_argument("--wave", type=int, choices=(1, 2), required=True)
    add("candidates", cmd_candidates, "out")
    add("models", cmd_models, "file")
    add("classify", cmd_classify, "review", "out")
    record = add("record", cmd_record, "comments", "marker", "head", "review", "out")
    record.add_argument(
        "--outcome", choices=("blocked", "clear", "cleared", "override", "none"), required=True
    )
    record.add_argument("--fork", default="", help="needed by a lane with one verdict")
    record.add_argument("--cleared", default="", help="F<n> ids the adjudicator downgraded")
    add("footer", cmd_footer, "out")
    args = parser.parse_args(argv)
    return int(args.run(args))


if __name__ == "__main__":
    raise SystemExit(main())
