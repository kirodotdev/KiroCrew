#!/usr/bin/env python3
"""Pick the recorded decisions and running projects a review should know about.

``docs/decisions/`` and ``docs/request-for-change/`` hold what this repository already
decided and what it is building. A reviewer that does not know them reports a decided
behaviour as a defect, asks for a part another pull request brings, or misses that a change
undoes a decision. There are far too many records to read on every run, so this script
ranks them by the words they share with the change and hands a lane the nearest ones.

Everything it prints comes from the BASE commit. The pull request's text and paths only
choose which records are shown, so a pull request cannot add to, or edit, what the
reviewer is told was decided. The full text of each record is written beside the list,
because the checkout under review may hold another version of the file.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import sys
from collections import Counter
from typing import NamedTuple

DECISIONS = "docs/decisions"
PROJECTS = "docs/request-for-change"
# How many records of each kind a reviewer gets. On 181 merged pull requests whose
# description links a record, these counts hold 84% of the linked ones.
MAX_DECISIONS = 10
MAX_PROJECTS = 6
MAX_DONE = 2
MAX_CITED = 20
# A lane reads the list with one command, and a longer output reaches the model cut.
MAX_BYTES = 20_000
# A ``draft`` decides nothing, and a superseded or withdrawn plan no longer does.
RUNNING = ("accepted", "in-progress", "partial")
DONE = ("implemented",)
NAMED = "also named in"
SUPERSEDED = "superseded, in whole or in part, by"
# In the folder of the copies: the names of the records that can settle a finding.
SETTLES = "settles.txt"

# The one way to change a decision (docs/decisions/README.md, rule 3).
SUPERSEDES_RE = re.compile(r"^Supersedes:(?! *none\b)(.*(?:\n(?! *(?:[-*#]|[\w-]+:|$)).+)*)", re.M)
RECORD_RE = re.compile(r"(?:20\d\d-\d\d-\d\d-|rfc-)[\w.-]+?\.md")
FILE_RE = re.compile(r"(?<![\w.-])(?:([\w.-]+)/)?([\w.-]+\.md)(?![.-]?[A-Za-z0-9])", re.A)
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
STOP = frozenset(
    "the and for with that this are was not from when what which who how then than can has have"
    " had does did but one two new all any each every only own same more most into after before"
    " while still never now per via use uses used using add adds added fix fixes make makes set"
    " sets get gets test tests src crew tsx kiro self return def import none true false str int"
    " list dict".split()
)
# BM25: how fast a repeated word stops counting, and how much a long record is discounted.
K1, B = 1.2, 0.6


class Record(NamedTuple):
    path: str
    title: str
    status: str
    says: str
    text: str


def _run(git: str, *args: str, stdin: str = "") -> bytes:
    return subprocess.run(
        [git, *args], input=stdin.encode(), capture_output=True, check=True
    ).stdout


def words(text: str) -> list[str]:
    """The words of *text*, with camelCase and snake_case names taken apart."""
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).replace("_", " ")
    found = [word.lower() for word in WORD_RE.findall(text)]
    found = [word for word in found if len(word) > 2 and word not in STOP]
    return [w[:-1] if len(w) > 4 and w[-1] == "s" and w[-2] != "s" else w for w in found]


def _record(path: str, text: str) -> Record:
    title = re.search(r"^# (.+)", text, re.M)
    status = re.search(r"^status:\s*[\"']?([\w-]+)", text, re.M)
    decided = re.search(r"^## Decision\s+(.+?)(?:\n\s*\n|\Z)", text, re.M | re.S)
    said = " ".join(decided.group(1).split()) if decided else ""
    said = f"{said[:397]}..." if len(said) > 400 else said
    return Record(
        path,
        title.group(1).strip() if title else os.path.basename(path),
        status.group(1) if status else "",
        said,
        text,
    )


def read_records(base: str, git: str = "git") -> list[Record]:
    """Every record of the base commit, read in one ``git cat-file``."""
    listed = _run(git, "ls-tree", "-r", "-z", base, "--", DECISIONS, PROJECTS).decode().split("\0")
    blobs = [
        (entry.split()[2], path)
        for entry, _, path in (row.partition("\t") for row in listed)
        if re.fullmatch(rf"(?:{DECISIONS}|{PROJECTS})/[^/]+\.md", path)
        and not path.endswith("/README.md")
    ]
    raw = _run(git, "cat-file", "--batch", stdin="".join(f"{blob}\n" for blob, _ in blobs))
    records, at = [], 0
    for _, path in blobs:
        start = raw.index(b"\n", at) + 1
        size = int(raw[at : start - 1].split()[2])
        records.append(_record(path, raw[start : start + size].decode("utf-8", "replace")))
        at = start + size + 1
    return records


def cited(records: list[Record], text: str) -> list[str]:
    """The records whose file name stands in *text*, in the order of the text.

    Only the whole name counts: `draft-2026-01-01-x.md` and `2026-01-01-x.md.patch` are
    other files, and so is the same name in another folder.
    """
    paths = {os.path.basename(record.path): record.path for record in records}
    named = []
    for folder, name in FILE_RE.findall(text):
        path = paths.get(name.lstrip("_"))  # `_name.md_` is a name in italics.
        if path and folder in ("", ".", "..", path.split("/")[1]):
            named.append(path)
    return list(dict.fromkeys(named))


def named_in(records: list[Record]) -> dict[str, list[str]]:
    """``record -> the records that name it`` and can have changed it.

    What a record does to one it names is told in free words, so the reader gets both. A plan
    that is not agreed changes nothing, and neither does an entry with an earlier date.
    """
    out: dict[str, list[str]] = {}
    for record in records:
        if record.status and record.status not in RUNNING + DONE:
            continue
        for path in cited(records, record.text):
            both = path.startswith(DECISIONS) and record.path.startswith(DECISIONS)
            if path != record.path and not (both and _day(record.path) < _day(path)):
                out.setdefault(path, []).append(record.path)
    return out


def superseded(records: list[Record]) -> dict[str, list[str]]:
    """``entry -> every entry that supersedes it``: a later one can have a later one itself."""
    direct: dict[str, list[str]] = {}
    for record in records:
        for line in SUPERSEDES_RE.findall(record.text) if not record.status else ():
            for path in cited(records, line):
                direct.setdefault(path, []).append(record.path)
    out = {}
    for path in direct:
        chain = [path]
        for one in chain:  # Grows.
            chain += [new for new in direct.get(one, []) if new not in chain]
        out[path] = chain[1:]
    return out


def _day(path: str) -> str:
    return os.path.basename(path)[:10]


def rank(records: list[Record], query: Counter[str]) -> list[Record]:
    """*records* by BM25 over the title, which counts four times, and the first page."""
    bags = [Counter(words(r.title) * 4 + words(r.text[:2500])) for r in records]
    seen = Counter(word for bag in bags for word in bag)
    average = sum(sum(bag.values()) for bag in bags) / max(len(bags), 1)
    scored = []
    for record, bag in zip(records, bags):
        score = 0.0
        length = K1 * (1 - B + B * sum(bag.values()) / average)
        for word, weight in query.items():
            if bag[word]:
                rare = math.log(1 + (len(bags) - seen[word] + 0.5) / (seen[word] + 0.5))
                score += weight * rare * bag[word] * (K1 + 1) / (bag[word] + length)
        scored.append((score, record.path, record))
    return [record for score, _, record in sorted(scored, reverse=True) if score > 0]


def query_of(intent: str, paths: list[str]) -> Counter[str]:
    """What the change is about: its title, its description and the paths it changes."""
    title, _, body = intent.partition("\n")
    query: Counter[str] = Counter()
    for text, weight in (
        (title, 3.0),
        (RECORD_RE.sub("", body), 1.0),
        (" ".join(paths), 1.0),
    ):
        for word, count in Counter(words(text)).items():
            query[word] += weight * min(1 + math.log(count), 2.5)  # type: ignore[assignment]
    return query


def select(records: list[Record], intent: str, paths: list[str]) -> list[Record]:
    """The records to show: the ones the description cites, then the nearest."""
    by_path = {record.path: record for record in records}
    live = [r for r in records if not r.status or r.status in RUNNING + DONE]
    ranked = rank(live, query_of(intent, paths))
    chosen = [by_path[path] for path in cited(records, intent)[:MAX_CITED]]
    for kinds, most in ((("",), MAX_DECISIONS), (RUNNING, MAX_PROJECTS), (DONE, MAX_DONE)):
        chosen += [record for record in ranked if record.status in kinds][:most]
    return list(dict.fromkeys(chosen))


def linked(records: list[Record], intent: str, folder: str) -> list[str]:
    """The ``docs/decisions/`` entries *intent* links, as lines of the RFC status list.

    An entry that a later one supersedes gets the status of an RFC that main left in a part,
    ``partial``. The reader is told each record that names it as well, without a status: the
    description does not link that one. All come with a copy of their text in *folder*, as
    the checkout under review may hold another version, or none.
    """
    by_path = {record.path: record for record in records}
    named, gone = named_in(records), superseded(records)
    links = [path for path in cited(records, intent) if path.startswith(DECISIONS)]
    lines = []
    for path in links:
        lines.append(f"{path}:status: {'partial' if path in gone else 'accepted'}")
        lines.append(f"{path}:text on the base commit: {save(by_path[path], folder)}")
        new = gone.get(path, [])
        for other in dict.fromkeys([*new, *named.get(path, [])]):
            how = SUPERSEDED if other in new else NAMED
            lines.append(f"{path}:{how}: {other}, copy: {save(by_path[other], folder)}")
            for last in gone.get(other, []) if how == NAMED else ():
                lines.append(f"{other}:{SUPERSEDED}: {last}, copy: {save(by_path[last], folder)}")
    return lines


def save(record: Record, folder: str) -> str:
    os.makedirs(folder, exist_ok=True)
    name = os.path.join(folder, os.path.basename(record.path))
    with open(name, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(record.text)
    return name


def row(record: Record, *notes: str) -> str:
    kind = f"project, {record.status}" if record.status else "decision"
    about = f"\n  {record.says}" if record.says and record.says != record.title else ""
    return (
        f"- **{record.title}** ({'; '.join(filter(None, (kind, *notes)))})\n"
        f"  `{record.path}`{about}\n"
    )


def _names(how: str, paths: list[str], gone: dict[str, list[str]]) -> str:
    """*paths* after *how*, each with the entries that supersede it."""
    names = []
    for path in paths:
        later = _names(SUPERSEDED, gone.get(path, []), {})
        names.append(f"`{os.path.basename(path)}`" + (f" ({later})" if later else ""))
    return f"{how} {', '.join(names)}" if names else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--base", required=True, help="the commit the records are read from")
    parser.add_argument("--git", default="git", help="the git to run")
    parser.add_argument("--intent", required=True, help="file: the title, then the description")
    parser.add_argument("--patch", help="file: the diff under review")
    parser.add_argument("--guide", help="file: how a reviewer uses the records")
    parser.add_argument("--out", required=True, help="folder for the full text of each record")
    parser.add_argument("--linked", action="store_true", help="only the status of linked entries")
    args = parser.parse_args(argv)
    with open(args.intent, encoding="utf-8", errors="replace") as handle:
        intent = re.sub(r"<!--.*?-->", "", handle.read(), flags=re.S)
    # The labels of the lanes' own copy are not words about the change.
    intent = re.sub(r"\ATitle: (.*)\n+Description:\n", r"\1\n\n", intent)
    if args.linked:
        lines = linked(read_records(args.base, args.git), intent, args.out)
        print("".join(f"{line}\n" for line in lines), end="")
        return 0
    if not (args.patch and args.guide):
        parser.error("--patch and --guide are needed without --linked")
    with open(args.patch, encoding="utf-8", errors="replace", newline="\n") as handle:
        paths = re.findall(r'^diff --git "?a/.*? "?b/(.*?)"?$', handle.read(), re.M)
    records = read_records(args.base, args.git)
    chosen = select(records, intent, paths)
    if not chosen:
        return 0
    by_path = {record.path: record for record in records}
    cites = cited(records, intent)
    named, gone = named_in(records), superseded(records)
    rows = ""
    given: set[str] = set()
    for record in chosen:
        by, new = named.get(record.path, []), gone.get(record.path, [])
        told = row(
            record,
            "the description cites it" if record.path in cites else "",
            _names(SUPERSEDED, new, {}),
            _names(NAMED, [path for path in by if path not in new], gone),
        )
        if len((rows + told).encode()) > MAX_BYTES:
            break
        rows += told
        given.update((record.path, *by, *new))
        given.update(last for path in by for last in gone.get(path, []))
    for path in given:
        save(by_path[path], args.out)
    # A plan changes in parts while it is built, and a superseded entry can have lost the part
    # in question. Neither settles a finding by itself.
    settles = "".join(
        f"{os.path.basename(path)}\n"
        for path in sorted(given)
        if path.startswith(DECISIONS) and path not in gone
    )
    with open(os.path.join(args.out, SETTLES), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(settles)
    with open(args.guide, encoding="utf-8") as handle:
        guide = handle.read().replace("__FOLDER__", args.out)
    if "__RECORDS__" not in guide:
        raise SystemExit("The guide is missing or has no place for the records.")
    print(guide.replace("__RECORDS__", rows.rstrip()))
    return 0


if __name__ == "__main__":
    # The caller reads UTF-8, and a pipe on Windows has another default.
    getattr(sys.stdout, "reconfigure")(encoding="utf-8", newline="\n")
    raise SystemExit(main())
