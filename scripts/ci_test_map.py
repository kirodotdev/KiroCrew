#!/usr/bin/env python3
"""The record of what each backend test uses: make it, check it, and ask it about a diff.

    python3 scripts/ci_test_map.py build PARTS [PARTS ...] --out FILE [--jobs N]
    python3 scripts/ci_test_map.py check FILE
    python3 scripts/ci_test_map.py select FILE [--base B] [--head H] [--why TEST]

`build` merges what `scripts/ci_test_deps_record.py` wrote into FILE. PARTS are its
directories, one per shard, all recorded at the commit that is checked out.
`scripts/ci_test_deps_bundle.py` says what FILE holds.

`check` exits 1 for a record that knows too little of the suite to be trusted.

`select` prints the test files that the change from B to H (default: the last commit)
can affect, each with the number of its tests, or `new` for a file the record does not
know, which runs whole. It exits 3 when everything must run. With `--why` it says what
selects one `file::test`. The rules are in `scripts/ci_test_deps_select.py`.

`.github/workflows/test-map.yml` makes a record several times a day. CI and the local gate
ask it through `scripts/ci_test_selection.py`, which also decides for Windows.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_test_deps_bundle as bundle  # noqa: E402  (path set immediately above)
import ci_test_deps_select as engine  # noqa: E402
import ci_test_selection as selection  # noqa: E402

RUN_EVERYTHING = 3


def build(args: argparse.Namespace) -> int:
    meta = bundle.build(args.parts, args.out.absolute(), REPO_ROOT, args.jobs)
    print(f"{args.out}: {args.out.stat().st_size / 1e6:.1f} MB, {json.dumps(meta)}")
    return 0


def check(args: argparse.Namespace) -> int:
    record = bundle.Record(args.record)
    why = bundle.check(record, REPO_ROOT)
    print("\n".join([why or "the record is usable", *bundle.run_whole(record)]))
    return 1 if why else 0


def select(args: argparse.Namespace) -> int:
    began = time.monotonic()
    record = bundle.Record(args.record)
    selected, search = engine.select(record, REPO_ROOT, args.base, args.head)
    if selected.everything or search is None:
        print(f"run everything: {selected.everything}")
        return RUN_EVERYTHING
    if args.why:
        path, _, name = args.why.partition("::")
        if path not in record.summary:
            lines = ["the record does not know this file, so all of it runs"]
        elif name not in record.ids(path)[0]:
            runs = "one of them does" if path in selected.tests else "none of them does"
            lines = [
                f"the record does not know this test: it runs when others of its file do, and {runs}"
            ]
        else:
            lines = list(search.why(args.why)) or ["nothing in the diff reaches it"]
        print("\n".join(lines))
        return 0
    there = selection.files_at(search.repository, search.head)
    counts = {
        path: bin(selected.tests[path]).count("1") for path in there if path in selected.tests
    }
    print(
        f"{sum(counts.values())} of {record.meta['tests']} tests in {len(counts)} files, "
        f"{time.monotonic() - began:.1f} s",
        file=sys.stderr,
    )
    new = {path for path in there if selection.SUITE.fullmatch(path)} - set(record.summary)
    for path in sorted({*counts, *new}):
        print(path, counts.get(path, "new"))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="merge the parts of a recording run")
    make.add_argument("parts", nargs="+", type=Path)
    make.add_argument("--out", required=True, type=Path)
    make.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    make.set_defaults(run=build)
    test = commands.add_parser("check", help="say whether a record can be trusted")
    test.add_argument("record", type=Path)
    test.set_defaults(run=check)
    ask = commands.add_parser("select", help="name the tests a diff can affect")
    ask.add_argument("record", type=Path)
    ask.add_argument("--base", default="HEAD^1")
    ask.add_argument("--head", default="HEAD")
    ask.add_argument("--why", metavar="TEST", help="say what selects this `file::test`")
    ask.set_defaults(run=select)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
