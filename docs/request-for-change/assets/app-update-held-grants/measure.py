"""Count the app updates that would still ask the owner, for rfc-app-update-held-grants.md.

Run from a Kiro Crew checkout with ``PYTHONPATH=src``, so the rule measured is the
checkout's own ``apps.update_held_grants.held_on_update``:

    PYTHONPATH=src python3 docs/request-for-change/assets/app-update-held-grants/measure.py \
        --registry official-registry.json --workdir /some/scratch/dir \
        --until 2026-12-15T22:19:25Z --builtins-ref a87c834931

``--registry`` is ``catalog/official-registry.json`` from kirodotdev/KiroCrewApps at the
commit the RFC names. Each catalog app with a git source is cloned into ``--workdir``
(blob-less), and its ``app.json`` history is read up to its catalog ref (a branch is read
as it stood at ``--until``). The built-ins are read from this checkout's history up to
``--builtins-ref``. A bump is a change of ``version``; a release's manifest is the last
commit that carries that version. A bump counts from ``--since``.

For each bump the script takes the grant entries (``point_grants.grant_source``) the new
release adds against the previous one. The bump still asks the owner when one of them is
held by ``held_on_update``, or when an earlier release already declared it (an entry the
owner may have left waiting stays held). ``--replaced-only`` drops the second test, to
measure the rule that read only the replaced manifest. No agent tool is taken as turned
off. Prints one JSON summary.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter
from pathlib import Path

from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.update_held_grants import held_on_update

REPO = Path(__file__).resolve().parents[4]
SHA = re.compile(r"[0-9a-f]{40}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def releases(cwd: Path, ref: str, path: str) -> list[tuple[str, str, dict]]:
    """(version, commit date, manifest) per release, oldest first."""
    out: list[tuple[str, str, dict]] = []
    log = git(cwd, "log", "--reverse", "--format=%H %cI", ref, "--", path).split("\n")
    for line in filter(None, log):
        sha, date = line.split(" ", 1)
        try:
            manifest = json.loads(git(cwd, "show", f"{sha}:{path}"))
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        version = str(manifest.get("version", ""))
        if out and out[-1][0] == version:
            out[-1] = (version, out[-1][1], manifest)
        else:
            out.append((version, date, manifest))
    return out


def catalog_app(workdir: Path, entry: dict, until: str) -> tuple[Path, str, str] | None:
    src = entry["source"]
    dest = workdir / entry["name"]
    if not dest.exists():
        subprocess.run(
            ["git", "clone", "-q", "--filter=blob:none", "--no-checkout", src["url"], str(dest)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    ref = src.get("ref") or "HEAD"
    if not SHA.fullmatch(ref):
        branch = f"origin/{ref}"
        if git(dest, "branch", "-r", "--list", branch).strip():
            ref = git(dest, "rev-list", "-1", f"--before={until}", branch).strip()
            if not ref:
                return None
        else:
            ref = git(dest, "rev-parse", f"{ref}^{{commit}}").strip()
    subdir = (src.get("subdir") or "").strip("/")
    path = f"{subdir}/app.json" if subdir else "app.json"
    if not git(dest, "ls-tree", "--name-only", ref, path).strip():
        return None
    return dest, ref, path


def bumps(name: str, rels: list[tuple[str, str, dict]], since: str, replaced_only: bool):
    seen: dict[str, set[str]] = {}
    prev: dict[str, list[str]] | None = None
    for version, date, manifest in rels:
        declared = grant_source(manifest) or {}
        if prev is not None and date >= since:
            asks: set[str] = set()
            added_any = False
            for family, entries in declared.items():
                for entry in entries:
                    if entry in prev.get(family, ()):
                        continue
                    added_any = True
                    earlier = not replaced_only and entry in seen.get(family, set())
                    if held_on_update(family, entry) or earlier:
                        asks.add(family)
            yield {"app": name, "to": version, "adds": added_any, "asks": sorted(asks)}
        for family, entries in declared.items():
            seen.setdefault(family, set()).update(entries)
        prev = declared


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--until", required=True)
    parser.add_argument("--builtins-ref", required=True)
    parser.add_argument("--since", default="2026-09-01")
    parser.add_argument("--replaced-only", action="store_true")
    args = parser.parse_args()
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    apps = json.loads(Path(args.registry).read_text(encoding="utf-8"))["apps"]
    rows: list[dict] = []
    skipped: list[str] = []
    for entry in apps:
        if entry["source"].get("type") != "git":
            continue
        found = catalog_app(workdir, entry, args.until)
        if found is None:
            skipped.append(entry["name"])
            continue
        dest, ref, path = found
        rows += bumps(entry["name"], releases(dest, ref, path), args.since, args.replaced_only)
    builtins = "src/kiro_crew/apps/builtins"
    tree = git(REPO, "ls-tree", "-r", "--name-only", args.builtins_ref, builtins).split("\n")
    for path in (p for p in tree if p.endswith("/app.json")):
        rels = releases(REPO, args.builtins_ref, path)
        rows += bumps(f"builtin:{path.split('/')[-2]}", rels, args.since, args.replaced_only)
    adding = [r for r in rows if r["adds"]]
    print(
        json.dumps(
            {
                "bumps": len(rows),
                "apps_bumped": len({r["app"] for r in rows}),
                "adding": len(adding),
                "adding_apps": len({r["app"] for r in adding}),
                "no_longer_ask": sorted(f"{r['app']} {r['to']}" for r in adding if not r["asks"]),
                "still_ask_by_family": Counter(f for r in adding for f in r["asks"]),
                "not_measured": skipped,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
