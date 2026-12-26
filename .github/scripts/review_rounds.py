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
* a push that changes nothing in the pull request's own patch (a rebase) carries the
  verdict over without a model call.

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
  record    the state line for the comment
  footer    the round and the non-blocking list, for the comment
  lens, candidates, models
            the wide discovery (``gpt-discovery.sh``)
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import zlib
from typing import Any, Iterable, Optional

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
    r"world-readable|corrupt|data[ _-]?loss|lose[ _-]?data|data[ _-]?destr|irreversib|"
    r"unrecoverab"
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
# A later push with more changed lines than this gets the first review's wide discovery:
# what one pass misses in new code would count as reviewed from then on.
WIDE_DELTA_LINES = 300
MAX_ITEM_CHARS = 1500
# All candidates together have to fit one falsification prompt beside the contract.
MAX_CANDIDATE_CHARS = 45000
DISCOVERY_PASSES = 8
# A comment holds 65,536 characters; the review needs most of them.
MAX_STATE_CHARS = 12000

BLOCKING_RE = re.compile(r"^\s*[-*]?\s*(\*\*)?BLOCKING([^A-Za-z0-9]|$)")
BLOCK_END_RE = re.compile(r"^\s*\[(?:[A-Z-]+-REVIEWED|BLOCK-MERGE)\]|^\s*[-*]?\s*(?:\*\*)?Notes:")
LOCATION_RE = re.compile(r"([\w.@+\-/\[\]()]+\.\w+)[`*]*(?::`?(\d+))?")
ANCHOR_RE = re.compile(r"^\s*[-*]?\s*(?:\*\*)?Anchor:(?:\*\*)?[\s`*]*([\w/\-]+)", re.M | re.I)
# The template's section on how the change is made. An author updates it with every fix.
APPROACH_RE = re.compile(r"^#{1,6}\s*what changed\b", re.M | re.I)
ITEM_ID_RE = re.compile(r"\[(R\d+-\d+)\]")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")


# ── the state line ──────────────────────────────────────────────────────────


def encode_state(lane: str, state: dict[str, Any]) -> str:
    """The comment line for ``state``. Detail is dropped to fit, never an open item."""
    state = json.loads(json.dumps(state))
    for chars, others in ((MAX_ITEM_CHARS, 40), (700, 20), (300, 20), (0, 20), (0, 0)):
        for item in state["open"]:
            item["text"] = item.get("text", "")[:chars]
        state["later"] = state["later"][:others]
        state["ruled"] = state["ruled"][:others]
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


def changed_lines(patch: str) -> dict[str, list[int]]:
    """``path -> the place of each added and removed line``, in new-file line numbers.

    Place 0 means "somewhere in this file": a mode change, a rename, a binary body and a
    deleted file have no line to name.
    """
    files: dict[str, list[int]] = {}
    path = ""
    place: Optional[int] = None
    for line in patch.split("\n"):
        header = HUNK_RE.match(line)
        if line.startswith("diff --git "):
            place = None
            named = re.match(r'diff --git "?a/.*?"? "?b/(.*?)"?$', line)
            path = named.group(1) if named else ""
            files.setdefault(path, [])
        elif header:
            place = int(header.group(1))
        elif place is None:
            if line.startswith("+++ b/"):
                path = line[6:].rstrip("\t")
                files.setdefault(path, [])
            elif line and not line.startswith(("index ", "--- ", "+++ ")):
                files[path].append(0)
        elif line[:1] in ("+", "-"):
            files[path].append(place)
            place += line[0] == "+"
        elif line[:1] == " ":
            place += 1
    return {name: places for name, places in files.items() if places}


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
        item.update(
            text=body.strip(),
            title=first.strip()[:240],
            file=where.group(1) if where else "",
            line=int(where.group(2) or 0) if where else 0,
            anchor=anchor.group(1).lower() if anchor else "",
            id=known.group(1) if known else "",
        )
    return parts, found


def _words(title: str) -> set[str]:
    tail = re.split(r"\s(?:--|—|–)\s", title)[-1]
    return set(re.findall(r"[a-z_]{4,}", tail.lower()))


def same_file(name: str, path: str) -> bool:
    """True when ``name`` is ``path`` or the end of it: a review sometimes shortens a path."""
    return name == path or bool(name) and path.endswith(f"/{name}")


def same_item(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """The same defect: the id the lane gave it, or the same file and most of the title."""
    if a.get("id") and a.get("id") == b.get("id"):
        return True
    one, two = str(a.get("file") or ""), str(b.get("file") or "")
    if not same_file(one, two) and not same_file(two, one):
        return False
    x, y = _words(a.get("title", "")), _words(b.get("title", ""))
    return bool(x | y) and len(x & y) >= SAME_TITLE * len(x | y)


def same_place(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two items within ``NEAR_LINES`` of each other, or one that names no line."""
    one, two = int(a.get("line") or 0), int(b.get("line") or 0)
    return not one or not two or abs(one - two) <= NEAR_LINES


def is_dangerous(item: dict[str, Any]) -> bool:
    """True when the adjudication fence withholds this finding from a downgrade."""
    chain = [line for line in item["lines"] if re.search(FENCE_CHAIN, line)]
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


def brief(item: dict[str, Any], **extra: Any) -> dict[str, Any]:
    keep = {k: item.get(k) for k in ("id", "file", "line", "anchor", "title")}
    return {**keep, **extra}


# ── commands ────────────────────────────────────────────────────────────────


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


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
        delta = _read(args.delta)
        if not state["open"] and intent != state.get("intent", ""):
            why = f"the goal in the description changed since the review of {state['head']}"
        elif not delta and not state["open"]:
            mode, why = "carry", f"the patch is the one reviewed at {state['head']}"
        else:
            # A new goal waits until the list is empty: a first review would drop the list.
            mode, why = "delta", f"the lane reviewed {state['head']} in full"
            plan["intent"] = state.get("intent", "")
    ranges = changed_lines(delta)
    plan.update(
        mode=mode,
        why=why,
        lines=changed_lines(_read(args.patch)),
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
        for item in found:
            if any(same_item(item, old) for old in state.get("open", [])):
                item["repeat"] = True
            elif is_dangerous(item) or not is_covered(item, plan):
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
        text = "\n".join(
            line for line in text.split("\n") if not line.strip().startswith("[BLOCK-MERGE]")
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
    if plan["mode"] == "first":
        print(_read(os.path.join(args.out, "gpt-first-review.md")))
    elif plan["mode"] == "delta":
        nonce = secrets.token_hex(16)
        ask = _read(os.path.join(args.out, "gpt-re-review.md"))
        print(ask.replace("__DELTA_FILE__", args.delta).replace("__HEAD_SHA__", plan["head"]))
        print(f"OPEN_BEGIN::{nonce}\n{_read(os.path.join(args.out, 'open.md'))}OPEN_END::{nonce}")
    return 0


def cmd_carry(args: argparse.Namespace) -> int:
    state = json.loads(_read(os.path.join(args.out, "plan.json")))["state"]
    print("No findings.\n")
    print(
        f"This pull request's own patch is the one this lane reviewed at {state['head']}, and "
        "nothing it raised is open. A rebase gives it nothing new to read, so no model ran.\n"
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
    return out[:MAX_ITEMS]


def cmd_record(args: argparse.Namespace) -> int:
    """The state after this run. A run with no verdict keeps the state it was given."""
    prior = read_state(_load_comments(args.comments), args.marker, args.lane)
    plan_path = os.path.join(args.out, "plan.json")
    plan = json.loads(_read(plan_path)) if os.path.isfile(plan_path) else {}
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
    state = plan["state"] or {"round": 0, "head": "", "open": [], "later": [], "ruled": []}
    round_no = state["round"] + (state["head"] != args.head)
    _, found = split_findings(_read(args.review))
    cleared = set(args.cleared.split()) if args.cleared else set()
    known = list(state["open"])
    opened: list[dict[str, Any]] = []
    ruled: list[dict[str, Any]] = []
    for number, item in enumerate(found, 1):
        same = [o for o in known if same_item(item, o)]
        old = next((o for o in same if o.get("id") == item["id"] or same_place(item, o)), None)
        old = old or next(iter(same), None)
        item["id"] = old["id"] if old and old.get("id") else f"R{round_no}-{number}"
        if old:
            known.remove(old)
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
    new_state = {
        "round": round_no,
        "head": args.head,
        "fork": plan["fork"],
        "intent": plan["intent"],
        "open": opened,
        "ruled": _merge(state["ruled"], ruled),
        "later": _merge(state["later"], moved),
    }
    print(encode_state(args.lane, new_state))
    return 0


def cmd_footer(args: argparse.Namespace) -> int:
    """The round and the non-blocking list for the comment, from the state line on stdin."""
    state = decode_state(sys.stdin.readline(), args.lane)
    plan_path = os.path.join(args.out, "plan.json")
    if not state or not os.path.isfile(plan_path):
        return 0
    plan = json.loads(_read(plan_path))
    did = {
        "first": "this run read the whole diff and set the list",
        "delta": "this run settled the open items and read what the author changed since",
        "carry": "the author changed nothing since",
    }[plan["mode"]]
    print(f"\n_Review round {state['round']}: {plan['why']}; {did}._")
    if state["later"]:
        print("\n### Later (does not block)\n")
        print(
            "Found on code the author did not change since the last review. Fix a cheap one with "
            "your next push, or list them in one follow-up issue.\n"
        )
        for item in state["later"][:20]:
            title = re.sub(r"^\W*BLOCKING\W*", "", str(item.get("title", ""))).replace("\n", " ")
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
    record.add_argument("--cleared", default="", help="F<n> ids the adjudicator downgraded")
    add("footer", cmd_footer, "out")
    args = parser.parse_args(argv)
    return int(args.run(args))


if __name__ == "__main__":
    raise SystemExit(main())
