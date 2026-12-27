"""`.github/scripts/review_diff.py`: the diff the AI review lanes read.

The builder prints `git diff --no-color <range>` with the body of each whole-file
deletion off the security-relevant paths replaced by a stub, each locale catalog
hunk that removes lines and adds none replaced by a stub plus one list of the key
paths removed, and the body of each media file added or modified on one path whose
new bytes hold a NUL byte replaced by a stub. These cases run it against a real
repository (the omission rules), read the real gate lists (the kept set), and read
the lanes' workflows (every lane runs the base commit's copy, and a raw `git diff`
survives only as the bootstrap branch).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from _checkout_retry import without_retries
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / ".github" / "scripts" / "review_diff.py"
WORKFLOWS = ROOT / ".github" / "workflows"
GPT_REPO_CONTEXT = ROOT / ".github" / "review-prompts" / "gpt-repo-context.md"
#: The gate lists the builder reads at the base commit.
GATE_LISTS = (
    ".github/scripts/sensitive_change_review.py",
    ".github/workflows/security-scope-review.yml",
)

_FORK_STEP = "Fetch authentic diff"
#: Each lane on the builder, and the start of the name of the step that writes the
#: diff its reviewer reads.
LANE_STEPS = {
    "claude-review.yml": "Prefetch the reviewable diff (data only)",
    "codex-review.yml": "Prefetch the review diff (data only)",
    "design-review.yml": "Prefetch the diff as a data file",
    "ux-review.yml": "Prefetch the diff as a data file",
    "first-principles-review.yml": "Prefetch the change as data files",
    "fork-opus-review.yml": _FORK_STEP,
    "fork-gpt-review.yml": _FORK_STEP,
    "fork-design-review.yml": _FORK_STEP,
    "fork-ux-review.yml": _FORK_STEP,
    "fork-first-principles-review.yml": _FORK_STEP,
    # Built in the credential-free `diff` job and handed to `generate`.
    "security-scope-review.yml": "Build the review diff",
}
#: Workflows that write a raw `git diff` to a patch file, and why they may.
RAW_DIFF_WORKFLOWS = {
    # Its `generate` job computes the diff, holds the Bedrock credential and runs no
    # Python at all (test_ai_review_workflows_scope_isolation.py), and a
    # credential-free job ahead of it would have to resolve the pull request
    # itself, which takes `pull-requests: read` and a second copy of the resolver.
    "fork-security-scope-review.yml",
    # A deterministic scan, not a model, and it must see every line.
    "fork-internal-content-scan.yml",
}
SCOPE_LANE = "security-scope-review.yml"
SCOPE_ARTIFACT = "security-scope-diff"
#: The byte cap the capped lanes fail closed on: a 1M-token model window, less room for
#: the prompt, the files a reviewer reads and its answer.
REVIEW_DIFF_CAP = 2_500_000
#: The lanes that fail closed on a diff over that many bytes.
CAPPED_LANES = (
    "design-review.yml",
    "ux-review.yml",
    "fork-opus-review.yml",
    "fork-gpt-review.yml",
    "fork-design-review.yml",
    "fork-ux-review.yml",
    "fork-first-principles-review.yml",
)
_BASE_SHA_EXPR = {
    "same-repo": "${{ github.event.pull_request.base.sha }}",
    "fork": "${{ steps.pr.outputs.base_sha }}",
}
_STUB = "[review-diff] body omitted: {path} was deleted whole (removed lines: {removed})"
_ATTR_PROBE = (
    'if git --attr-source="$BASE_SHA" rev-parse --verify -q "$BASE_SHA^{commit}"'
    " > /dev/null 2>&1; then"
)
_SECTION = re.compile(r"(?m)^(?=diff --git )")

_real_git = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("git") is None,
    reason="builds a real repository; the Linux and macOS runners cover it",
)


@pytest.fixture(scope="module")
def mod():
    return load_skill_script("review_diff", BUILDER)


# ── the omission rules, against a real repository ──────────────────────────────


class _Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_GLOBAL=str(path.parent / "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid",
        )
        env.update(git_maintenance_off_entries(env))
        self.env = env
        path.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=self.path,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout

    def commit(self, files: dict[str, str | bytes | None]) -> str:
        for rel, body in files.items():
            if body is None:
                self.git("rm", "-q", "--", rel)
                continue
            target = self.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(body, bytes):
                target.write_bytes(body)
            else:
                target.write_text(body, encoding="utf-8", newline="\n")
            self.git("add", "--", rel)
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD").strip()


def _lines(stem: str, count: int) -> str:
    return "".join(f"{stem}_line_{i} = {i}\n" for i in range(count))


#: Deleted at the head and omitted: an ordinary text file, a binary one, and a
#: path git has to quote.
BIG = "src/kiro_crew/legacy_copy/big.py"
LOGO = "src/kiro_crew/legacy_copy/logo.png"
QUOTED = "src/kiro_crew/legacy_copy/naïve name.py"
#: Unique to QUOTED's header however git spells the rest of it.
QUOTED_NEEDLE = "ve name.py"
#: Deleted at the head and kept whole, one per source of the kept set.
KEPT_DELETIONS = (
    "src/kiro_crew/security/demo_rules.py",  # KEPT_BEYOND_THE_GATE_LISTS (command floor)
    "scripts/deny_diff.py",  # the SCOPE-SURFACE array only
    "src/kiro_crew/dashboard/route_access.py",  # KEPT_BEYOND_THE_GATE_LISTS
    ".github/workflows/demo-gate.yml",  # a CI gate, the same supplement
    "test/test_denied_commands_security.py",  # a pin AGENTS.md names, likewise
)
MODIFIED = "src/kiro_crew/notes.py"
RENAMED_FROM = "src/kiro_crew/old_name.py"
RENAMED_TO = "src/kiro_crew/new_name.py"


def _rendered_diff(repo: _Repo, mod, base_commit: str, rng: str) -> str:
    """`git diff` for `rng` rendered as the builder renders it at `base_commit`."""
    render = mod.rendering(base_commit, cwd=str(repo.path), env=repo.env)
    return repo.git(*render.prefix, "diff", "--no-color", *render.patch, rng)


def _rendered_patch(repo: _Repo, mod, base_commit: str, rng: str) -> bytes:
    """`_rendered_diff` as git's bytes, for a range whose text hunks are not all UTF-8."""
    render = mod.rendering(base_commit, cwd=str(repo.path), env=repo.env)
    return subprocess.run(
        ["git", *render.prefix, "diff", "--no-color", *render.patch, rng],
        cwd=repo.path,
        env=repo.env,
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory, mod) -> dict:
    repo = _Repo(tmp_path_factory.mktemp("review-diff") / "repo")
    bare = repo.commit({"README.md": "r\n"})
    base_files: dict[str, str | bytes | None] = {
        rel: (ROOT / rel).read_text(encoding="utf-8") for rel in GATE_LISTS
    }
    base_files.update(
        {
            BIG: _lines("big", 7),
            LOGO: b"\x89PNG\r\n\x1a\n\x00\x00\x00binary",
            QUOTED: _lines("quoted", 2),
            MODIFIED: "keep_one = 1\nremoved_line = 2\nkeep_two = 3\n",
            RENAMED_FROM: _lines("renamed", 10),
        }
    )
    base_files.update({rel: _lines(Path(rel).stem, 3) for rel in KEPT_DELETIONS})
    base = repo.commit(base_files)
    repo.git("mv", "--", RENAMED_FROM, RENAMED_TO)
    renamed = _lines("renamed", 10).replace("renamed_line_9 = 9", "renamed_line_9 = 90")
    head_files: dict[str, str | bytes | None] = {
        BIG: None,
        LOGO: None,
        QUOTED: None,
        MODIFIED: "keep_one = 1\nadded_line = 2\nkeep_two = 3\n",
        RENAMED_TO: renamed,
    }
    head_files.update({rel: None for rel in KEPT_DELETIONS})
    head = repo.commit(head_files)
    # One interpreter child for the module: the CLI as the lanes run it.
    built = subprocess.run(
        [sys.executable, str(BUILDER), "--base-commit", base, f"{base}..{head}"],
        cwd=repo.path,
        env=repo.env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout
    return {
        "repo": repo,
        "bare": bare,
        "base": base,
        "head": head,
        "built": built,
        "raw": _rendered_diff(repo, mod, base, f"{base}..{head}"),
    }


#: Edited at the head, which also adds a `.gitattributes` the checkout then holds.
ATTR_TARGET = "src/kiro_crew/attr_target.py"


@pytest.fixture(scope="module")
def attr_world(tmp_path_factory: pytest.TempPathFactory) -> dict:
    repo = _Repo(tmp_path_factory.mktemp("review-diff-attrs") / "repo")
    base = repo.commit({ATTR_TARGET: "old_value = 1\n"})
    head = repo.commit({".gitattributes": "*.py -diff\n", ATTR_TARGET: "new_value = 2\n"})
    return {"repo": repo, "base": base, "rng": f"{base}..{head}"}


def _sections(patch: str) -> list[str]:
    return [s for s in _SECTION.split(patch) if s.startswith("diff --git ")]


def _section(patch: str, needle: str) -> str:
    (hit,) = [s for s in _sections(patch) if needle in s.split("\n", 1)[0]]
    return hit


def _header(section: str) -> list[str]:
    """The section's lines before its first hunk or binary marker."""
    out: list[str] = []
    for line in section.split("\n"):
        if line.startswith(("@@ ", "Binary files ")):
            break
        out.append(line)
    return [line for line in out if line]


@_real_git
class TestTheBuiltDiff:
    def test_a_whole_file_deletion_keeps_its_header_and_a_stub_counting_its_lines(
        self, world: dict
    ) -> None:
        raw = _section(world["raw"], BIG)
        built = _section(world["built"], BIG)
        header = _header(raw)
        assert header[1].startswith("deleted file mode "), header
        assert header[-2:] == [f"--- a/{BIG}", "+++ /dev/null"], header
        assert built == "\n".join(header + [_STUB.format(path=BIG, removed=7)]) + "\n"
        assert "big_line_" not in world["built"]

    def test_a_binary_deletion_counts_a_dash(self, world: dict) -> None:
        built = _section(world["built"], LOGO)
        assert built.rstrip("\n").endswith(_STUB.format(path=LOGO, removed="-"))
        assert "Binary files " not in built

    def test_a_path_git_quotes_is_matched_as_git_prints_it(self, world: dict, mod) -> None:
        raw = _section(world["raw"], QUOTED_NEEDLE)
        built = _section(world["built"], QUOTED_NEEDLE)
        quoted = mod.quote_path(QUOTED.encode("utf-8")).decode("ascii")
        assert quoted.startswith('"') and "\\303\\257" in quoted, quoted
        assert raw.split("\n", 1)[0] == built.split("\n", 1)[0]
        assert _STUB.format(path=quoted, removed=2) in built
        assert "quoted_line_" not in world["built"]

    def test_the_first_line_counts_the_omitted_bodies(self, world: dict) -> None:
        first, rest = world["built"].split("\n", 1)
        assert first.startswith("[review-diff] 3 whole-file deletions below show only"), first
        assert rest.startswith("diff --git ")
        assert not world["raw"].startswith("[review-diff]")

    def test_a_modified_file_keeps_every_hunk_line(self, world: dict) -> None:
        built = _section(world["built"], MODIFIED)
        assert built == _section(world["raw"], MODIFIED)
        assert "\n-removed_line = 2\n" in built
        assert "\n+added_line = 2\n" in built

    @pytest.mark.parametrize("path", KEPT_DELETIONS)
    def test_a_deletion_on_a_security_relevant_path_keeps_its_body(
        self, world: dict, path: str
    ) -> None:
        built = _section(world["built"], path)
        assert built == _section(world["raw"], path)
        assert "deleted file mode " in built
        assert f"\n-{Path(path).stem}_line_2 = 2\n" in built

    def test_a_rename_is_unchanged(self, world: dict) -> None:
        built = _section(world["built"], RENAMED_TO)
        assert built == _section(world["raw"], RENAMED_TO)
        assert f"rename from {RENAMED_FROM}\n" in built
        assert f"rename to {RENAMED_TO}\n" in built
        assert "\n+renamed_line_9 = 90\n" in built

    def test_every_other_byte_is_gits(self, world: dict) -> None:
        raw, built = _sections(world["raw"]), _sections(world["built"])
        assert len(raw) == len(built)
        omitted = (BIG, LOGO, QUOTED_NEEDLE)
        for want, got in zip(raw, built):
            head = want.split("\n", 1)[0]
            assert head == got.split("\n", 1)[0]
            if any(name in head for name in omitted):
                assert _header(got)[:-1] == _header(want), head
            else:
                assert got == want, head

    def test_a_diff_with_no_deletion_is_gits_own_output_but_for_media(
        self, world: dict, mod
    ) -> None:
        repo = world["repo"]
        rng = f"{world['bare']}..{world['base']}"
        got = mod.build(rng, world["base"], cwd=str(repo.path), env=repo.env).decode("utf-8")
        raw = _rendered_diff(repo, mod, world["base"], rng)
        # The range adds one image whose bytes hold a NUL byte; every other section is
        # git's, byte for byte.
        assert _section(got, LOGO).rstrip("\n").endswith(_MEDIA_STUB.format(path=LOGO))
        assert [s for s in _sections(got) if LOGO not in s.split("\n", 1)[0]] == [
            s for s in _sections(raw) if LOGO not in s.split("\n", 1)[0]
        ]

    def test_a_base_commit_without_the_gate_lists_omits_nothing(self, world: dict, mod) -> None:
        repo = world["repo"]
        rng = f"{world['base']}..{world['head']}"
        got = mod.build(rng, world["bare"], cwd=str(repo.path), env=repo.env).decode("utf-8")
        # No rule omits a body without the lists, the media rule included.
        assert "Binary files " in _section(got, LOGO)
        assert got == world["raw"]

    def test_the_checkout_attributes_hide_the_hunk_from_a_plain_diff(
        self, attr_world: dict
    ) -> None:
        """The control: without the builder the head's attribute does take effect."""
        plain = attr_world["repo"].git("diff", "--no-color", attr_world["rng"])
        assert "Binary files " in plain
        assert "+new_value = 2" not in plain

    def test_attributes_are_read_from_the_base_commit(self, attr_world: dict, mod) -> None:
        repo = attr_world["repo"]
        got = mod.build(attr_world["rng"], attr_world["base"], cwd=str(repo.path), env=repo.env)
        text = got.decode("utf-8")
        assert "\n-old_value = 1\n" in text and "\n+new_value = 2\n" in text
        assert "Binary files " not in text

    def test_a_git_without_attr_source_renders_every_file_as_text(
        self, attr_world: dict, mod, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.setattr(mod, "attr_source_supported", lambda *_a, **_k: False)
        repo = attr_world["repo"]
        got = mod.build(attr_world["rng"], attr_world["base"], cwd=str(repo.path), env=repo.env)
        text = got.decode("utf-8")
        assert "\n-old_value = 1\n" in text and "\n+new_value = 2\n" in text
        assert "Binary files " not in text
        err = capsys.readouterr().err
        assert err.count("cannot read attributes from the base commit") == 1, err


# ── removal-only locale catalog hunks ──────────────────────────────────────────

LOCALES = "website/src/i18n/locales"
#: A removal-only hunk, then a hunk that edits a value.
EN = f"{LOCALES}/en.json"
#: The same removal and nothing else, so the same key paths.
DE = f"{LOCALES}/de.json"
#: The removal and an edited value next to it, in ONE hunk.
FR = f"{LOCALES}/fr.json"
#: A removal-only hunk in a catalog that is not JSON before the change.
IT = f"{LOCALES}/it.json"
#: A removal-only hunk that moves a key instead of removing whole entries.
PT = f"{LOCALES}/pt.json"
#: The same removal as DE, in a file that is not a catalog.
NOT_CATALOGS = ("website/src/data/catalog.json", f"{LOCALES}/extra/de.json")
#: What EN's and DE's removal-only hunks remove.
RADAR_KEYS = ["apps.radar", "apps.radar.count_one", "apps.radar.count_other", "apps.radar.title"]
_HUNK = re.compile(r"(?m)^(?=@@ )")
_KEY_LINE = "[review-diff] removed key: "
_HUNK_STUB = (
    "[review-diff] hunk omitted: {path} removes lines and adds none (removed lines: {removed})"
)
#: PT before and after: dropping the `inner` object's two brace lines moves
#: `apps.radar.inner.name` to `apps.radar.name`, and the file stays valid JSON.
PT_BEFORE = (
    "{\n"
    '  "apps": {\n'
    '    "radar": {\n'
    '      "title": "Radar title pt",\n'
    '      "inner": {\n'
    '        "name": "Inner name pt"\n'
    "      }\n"
    "    }\n"
    "  }\n"
    "}\n"
)
PT_AFTER = PT_BEFORE.replace('      "inner": {\n', "").replace("      }\n", "")


def _catalog(lang: str) -> dict:
    """A catalog in the locale files' shape: nested objects of strings."""
    fillers = {f"filler_{i}": f"Filler {i} {lang}" for i in range(10)}
    return {
        "apps": {
            "keep": f"Kept title {lang}",
            "radar": {
                "title": f"Radar title {lang}",
                "count_one": f"{{{{count}}}} radar item {lang}",
                "count_other": f"{{{{count}}}} radar items {lang}",
            },
            "tail": f"Tail {lang}",
        },
        "common": {**fillers, "changed": f"Old wording {lang}"},
    }


def _dump(catalog: dict) -> str:
    return json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"


def _without_radar(catalog: dict, **apps: str) -> dict:
    out = json.loads(json.dumps(catalog))
    del out["apps"]["radar"]
    out["apps"].update(apps)
    return out


def _catalog_changes() -> dict[str, tuple[str, str]]:
    """Each changed file's text before and after."""
    en, de, fr, it = (_catalog(lang) for lang in ("en", "de", "fr", "it"))
    en_after = _without_radar(en)
    en_after["common"]["changed"] = "New wording en"
    comment = "{\n  // not JSON: a catalog carries no comment\n"
    changes = {
        EN: (_dump(en), _dump(en_after)),
        DE: (_dump(de), _dump(_without_radar(de))),
        FR: (_dump(fr), _dump(_without_radar(fr, tail="Tail fr, edited"))),
        IT: (
            _dump(it).replace("{\n", comment, 1),
            _dump(_without_radar(it)).replace("{\n", comment, 1),
        ),
        PT: (PT_BEFORE, PT_AFTER),
    }
    for rel in NOT_CATALOGS:
        other = _catalog(Path(rel).parent.name)
        changes[rel] = (_dump(other), _dump(_without_radar(other)))
    return changes


@pytest.fixture(scope="module")
def catalog_world(tmp_path_factory: pytest.TempPathFactory, mod) -> dict:
    repo = _Repo(tmp_path_factory.mktemp("review-diff-catalogs") / "repo")
    bare = repo.commit({"README.md": "r\n"})
    changes = _catalog_changes()
    before: dict[str, str | bytes | None] = {
        rel: (ROOT / rel).read_text(encoding="utf-8") for rel in GATE_LISTS
    }
    before.update({rel: text for rel, (text, _after) in changes.items()})
    base = repo.commit(before)
    head = repo.commit({rel: text for rel, (_before, text) in changes.items()})
    rng = f"{base}..{head}"
    built = mod.build(rng, base, cwd=str(repo.path), env=repo.env).decode("utf-8")
    return {
        "repo": repo,
        "bare": bare,
        "rng": rng,
        "built": built,
        "raw": _rendered_diff(repo, mod, base, rng),
    }


@_real_git
class TestTheCatalogHunks:
    def test_a_removal_only_hunk_is_a_stub_and_a_hunk_that_adds_keeps_its_body(
        self, catalog_world: dict
    ) -> None:
        header, removal, edit = _HUNK.split(_section(catalog_world["raw"], EN))
        assert "\n+" not in removal and "\n+" in edit, (removal, edit)
        stub = _HUNK_STUB.format(path=EN, removed=5)
        assert _section(catalog_world["built"], EN) == f"{header}{stub}\n{edit}"
        assert '\n+    "changed": "New wording en"\n' in edit

    def test_the_removed_key_paths_are_listed_once_and_no_value_is(
        self, catalog_world: dict
    ) -> None:
        built = catalog_world["built"]
        lines = built.split("\n")
        assert lines[0].startswith(
            f"[review-diff] 2 hunks in the locale catalogs ({LOCALES}/*.json) below remove lines"
            " and add none"
        ), lines[0]
        # EN and DE both remove the four keys; each is listed once, in order, up top.
        listed = [_KEY_LINE + key for key in RADAR_KEYS]
        assert lines[1 : len(listed) + 1] == listed
        assert [ln for ln in lines if ln.startswith(_KEY_LINE)] == listed
        assert lines[len(listed) + 1].startswith("diff --git ")
        assert _section(built, DE).endswith(_HUNK_STUB.format(path=DE, removed=5) + "\n")
        for lang in ("en", "de"):
            assert f"Radar title {lang}" not in built
            assert f"radar items {lang}" not in built

    def test_a_hunk_that_removes_and_adds_keeps_its_body(self, catalog_world: dict) -> None:
        built = _section(catalog_world["built"], FR)
        assert built == _section(catalog_world["raw"], FR)
        assert '\n-      "title": "Radar title fr",\n' in built
        assert '\n+    "tail": "Tail fr, edited"\n' in built

    @pytest.mark.parametrize("path", NOT_CATALOGS)
    def test_a_file_that_is_not_a_catalog_is_untouched(
        self, catalog_world: dict, path: str
    ) -> None:
        built = _section(catalog_world["built"], path)
        assert built == _section(catalog_world["raw"], path)
        assert '\n-      "title": "Radar title ' in built

    @pytest.mark.parametrize("path", (IT, PT))
    def test_a_catalog_hunk_that_is_not_whole_entries_keeps_its_body(
        self, catalog_world: dict, path: str
    ) -> None:
        raw = _section(catalog_world["raw"], path)
        # The control: every hunk removes lines and adds none, so only the parse keeps it.
        assert all("\n+" not in hunk for hunk in _HUNK.split(raw)[1:]), raw
        assert _section(catalog_world["built"], path) == raw

    def test_every_other_byte_is_gits(self, catalog_world: dict) -> None:
        raw, built = _sections(catalog_world["raw"]), _sections(catalog_world["built"])
        assert [s.split("\n", 1)[0] for s in raw] == [s.split("\n", 1)[0] for s in built]
        stubbed = {f"diff --git a/{rel} b/{rel}" for rel in (EN, DE)}
        for want, got in zip(raw, built):
            if want.split("\n", 1)[0] not in stubbed:
                assert got == want, want.split("\n", 1)[0]

    def test_a_base_commit_without_the_gate_lists_stubs_nothing(
        self, catalog_world: dict, mod
    ) -> None:
        repo = catalog_world["repo"]
        rng, bare = catalog_world["rng"], catalog_world["bare"]
        got = mod.build(rng, bare, cwd=str(repo.path), env=repo.env)
        assert got.decode("utf-8") == catalog_world["raw"]


_CATALOG_SECTION = (
    f"diff --git a/{DE} b/{DE}\nindex 1111111..2222222 100644\n--- a/{DE}\n+++ b/{DE}\n"
).encode("ascii")
_BEFORE = b'{\n  "a": "A",\n  "b": "B",\n  "c": "C"\n}\n'
_REMOVES_A = b'@@ -1,3 +1,2 @@\n {\n-  "a": "A",\n   "b": "B",\n'


def test_a_removal_of_whole_entries_is_stubbed_with_its_keys(mod) -> None:
    section, stubbed, keys = mod.stub_catalog_hunks(
        _CATALOG_SECTION + _REMOVES_A, DE, lambda: _BEFORE
    )
    stub = _HUNK_STUB.format(path=DE, removed=1).encode("ascii")
    assert section == _CATALOG_SECTION + stub + b"\n"
    assert (stubbed, keys) == (1, {"a"})


@pytest.mark.parametrize(
    ("hunk", "before"),
    (
        pytest.param(
            b'@@ -1,4 +1,2 @@\n {\n-  "a": "A",\n   "b": "B",\n', _BEFORE, id="miscounted"
        ),
        pytest.param(_REMOVES_A, _BEFORE.replace(b'"C"', b'"C",'), id="not-json-before"),
        pytest.param(_REMOVES_A, _BEFORE.replace(b'"A"', b'"Z"'), id="lines-not-the-blobs"),
        pytest.param(_REMOVES_A, b"\xff" + _BEFORE, id="not-utf-8"),
        pytest.param(
            b'@@ -3,3 +3,2 @@\n   "b": "B",\n-  "c": "C"\n }\n', _BEFORE, id="leaves-a-comma"
        ),
        pytest.param(b'@@ -1,2 +1,1 @@\n-{\n   "a": "A",\n', _BEFORE, id="removes-a-brace"),
    ),
)
def test_a_catalog_hunk_the_builder_cannot_prove_whole_keeps_its_body(
    mod, hunk: bytes, before: bytes
) -> None:
    """Fails closed: the lane sees more, never less."""
    section = _CATALOG_SECTION + hunk
    assert mod.stub_catalog_hunks(section, DE, lambda: before) == (section, 0, set())


def test_a_catalog_that_cannot_be_read_keeps_its_body(mod) -> None:
    def unreadable() -> bytes:
        raise mod.GitError("git cat-file exited 128")

    section = _CATALOG_SECTION + _REMOVES_A
    assert mod.stub_catalog_hunks(section, DE, unreadable) == (section, 0, set())


def test_a_catalog_is_read_only_for_a_hunk_that_adds_nothing(mod) -> None:
    """A change that only adds keys, the common one, costs no blob read."""

    def unread() -> bytes:
        raise AssertionError("read the catalog for a hunk that adds a line")

    section = _CATALOG_SECTION + b'@@ -1,2 +1,3 @@\n {\n+  "new": "N",\n   "a": "A",\n'
    assert mod.stub_catalog_hunks(section, DE, unread) == (section, 0, set())


# ── the kept set, from the real gate lists ─────────────────────────────────────


@pytest.fixture(scope="module")
def kept(mod):
    return mod.kept_paths_from_sources(
        *((ROOT / rel).read_text(encoding="utf-8") for rel in GATE_LISTS)
    )


@pytest.mark.parametrize(
    "path",
    (
        "src/kiro_crew/security/denied_rules_tables.py",
        "src/kiro_crew/security/paths_lists.py",
        "src/kiro_crew/sandbox.py",
        "src/kiro_crew/sandbox_launcher_parts/launch.py",
        "src/kiro_crew/hooks.py",
        "src/kiro_crew/hook_runtime/governance_gate.py",
        "src/kiro_crew/agent_sdk/tool_gate.py",
        "src/kiro_crew/acp_tool_gate.py",
        "src/kiro_crew/deny_guidance.py",
        "src/kiro_crew/builtin_skills/security-conductor/golden-paths.json",
        "src/kiro_crew/dashboard/route_access.py",
        "src/kiro_crew/dashboard/token_auth_paths.py",
        "src/kiro_crew/platform/governance.py",
        "src/kiro_crew/platform/governance_parts/catalog.py",
        "src/kiro_crew/platform/admission.py",
        "scripts/deny_diff.py",
        ".github/review-prompts/security-scope.md",
        ".github/review-prompts/gpt-review-core.md",
        ".github/workflows/fast-gate.yml",
        ".github/scripts/review_diff.py",
        ".github/actions/gh-rate-limit/action.yml",
        ".github/CODEOWNERS",
        "scripts/check_file_line_cap.py",
        "semgrep/test-determinism.yaml",
        "AUTOSDE.yaml",
        "website/AUTOSDE.yaml",
        "test/test_sandbox_governance_mask.py",
        "test/test_denied_commands_security.py",
        "test/test_security_gate_liveness.py",
        "test/test_mcp_cron_security_scripts.py",
        "test/test_cloud_config.py",
        "test/test_flake_pattern_ratchet.py",
    ),
)
def test_a_security_relevant_path_is_kept(kept, path: str) -> None:
    assert kept.keeps(path)


@pytest.mark.parametrize(
    "path",
    (
        "src/kiro_crew/apps/builtins/some_app/server.py",
        "src/kiro_crew/securityish/rules.py",
        "website/src/pages/Old.tsx",
        "docs/guides/old.md",
        "scripts/deny_diff_notes.txt",
        "test/test_some_feature.py",
    ),
)
def test_an_ordinary_path_is_omitted(kept, path: str) -> None:
    assert not kept.keeps(path)


def test_the_kept_set_is_read_from_both_gate_lists(mod, kept) -> None:
    sensitive = (ROOT / GATE_LISTS[0]).read_text(encoding="utf-8")
    surface = (ROOT / GATE_LISTS[1]).read_text(encoding="utf-8")
    assert set(mod.sensitive_globs_from_source(sensitive)) <= set(kept.globs)
    assert set(mod.KEPT_BEYOND_THE_GATE_LISTS) <= set(kept.globs)
    assert kept.pathspecs == mod.surface_from_workflow(surface)
    assert "src/kiro_crew/security/" in kept.pathspecs


@pytest.mark.parametrize(
    ("name", "printed"),
    (
        (b"src/a b.py", b"src/a b.py"),
        (b'src/a"b.py', b'"src/a\\"b.py"'),
        (b"src/a\\b.py", b'"src/a\\\\b.py"'),
        (b"src/a\tb.py", b'"src/a\\tb.py"'),
        (b"src/a\x01b.py", b'"src/a\\001b.py"'),
        ("src/é.py".encode("utf-8"), b'"src/\\303\\251.py"'),
    ),
)
def test_quote_path_spells_a_path_as_git_does(mod, name: bytes, printed: bytes) -> None:
    assert mod.quote_path(name) == printed


# ── every lane runs the builder's base-commit copy ─────────────────────────────


def _steps(workflow: str) -> list[dict]:
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return [step for job in doc["jobs"].values() for step in job.get("steps") or []]


def _code(run: str) -> list[str]:
    return [ln.strip() for ln in run.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def _diff_step(workflow: str, steps: list[dict] | None = None) -> dict:
    (step,) = [
        s
        for s in (_steps(workflow) if steps is None else steps)
        if str(s.get("name") or "").startswith(LANE_STEPS[workflow])
    ]
    return step


@pytest.mark.parametrize("workflow", sorted(LANE_STEPS))
def test_each_lane_runs_the_base_commit_copy_of_the_builder(workflow: str) -> None:
    step = _diff_step(workflow)
    side = "fork" if workflow.startswith("fork-") else "same-repo"
    assert (step.get("env") or {}).get("BASE_SHA") == _BASE_SHA_EXPR[side], workflow
    code = _code(step["run"])
    for line in (
        "builder=.github/scripts/review_diff.py",
        'if ! listed="$(git ls-tree --name-only "$BASE_SHA" -- "$builder")"; then',
        'staged="$(mktemp -d "$RUNNER_TEMP/review-diff.XXXXXX")/review_diff.py"',
        'git show "$BASE_SHA:.github/scripts/review_diff.py" > "$staged" \\',
    ):
        assert line in code, (workflow, line)
    (call,) = [ln for ln in code if "python3 " in ln]
    assert call.startswith('&& python3 "$staged" --base-commit "$BASE_SHA" '), (workflow, call)
    assert call.endswith('> "$PATCH" \\'), (workflow, call)


@pytest.mark.parametrize("workflow", sorted(LANE_STEPS))
def test_a_raw_diff_is_only_the_bootstrap_branch(workflow: str) -> None:
    """The one raw `git diff` a lane keeps runs only when the base has no builder."""
    steps = _steps(workflow)
    step = _diff_step(workflow, steps)
    for other in steps:
        code = _code(other.get("run") or "")
        raw = [i for i, ln in enumerate(code) if ln.startswith("git diff --no-color")]
        if other is not step:
            assert raw == [], (workflow, other.get("name"))
            continue
        assert len(raw) == 1, workflow
        branch = code.index("else")
        assert "is absent on the base commit" in code[branch + 1], workflow
        # Attributes from the base commit where git can, every file as text where not.
        probe = code.index(_ATTR_PROBE, branch)
        pinned = probe + 1
        assert code[pinned].startswith('git --attr-source="$BASE_SHA" diff --no-color ')
        inner_else = code.index("else", pinned)
        assert pinned < inner_else < raw[0] < code.index("fi", raw[0]), workflow
        assert code[raw[0]].endswith(' --text --no-textconv --no-ext-diff > "$PATCH" \\')
        # No line runs a checkout copy of the builder.
        for line in code:
            assert not re.search(r"python3?\s+\S*review_diff\.py", line), (workflow, line)


@pytest.mark.parametrize("workflow", sorted(LANE_STEPS))
def test_every_write_of_the_patch_fails_closed(workflow: str) -> None:
    """A git or builder failure must not leave a truncated patch for the reviewer."""
    code = _code(_diff_step(workflow)["run"])
    writes = [i for i, ln in enumerate(code) if '> "$PATCH"' in ln]
    assert len(writes) == 3, (workflow, writes)  # the builder, then both bootstrap forms
    for i in writes:
        assert code[i].endswith("\\"), (workflow, code[i])
        assert code[i + 1].startswith("|| {") and code[i + 1].endswith("exit 1; }"), (
            workflow,
            code[i + 1],
        )


@pytest.mark.parametrize("workflow", CAPPED_LANES)
def test_a_capped_lane_caps_the_builders_output(workflow: str) -> None:
    code = _code(_diff_step(workflow)["run"])
    call = next(i for i, ln in enumerate(code) if ln.startswith('&& python3 "$staged"'))
    cap = next(i for i, ln in enumerate(code) if f"-gt {REVIEW_DIFF_CAP} ]" in ln)
    assert call < cap, workflow


def test_no_other_workflow_hands_a_reviewer_a_raw_diff() -> None:
    writers = {
        path.name
        for path in WORKFLOWS.glob("*.yml")
        for step in _steps(path.name)
        for line in _code(step.get("run") or "")
        if "git diff --no-color" in line and '> "$PATCH"' in line
    }
    assert writers == set(LANE_STEPS) | RAW_DIFF_WORKFLOWS


def test_the_gpt_reviewer_reads_the_prefetched_file() -> None:
    """The GPT reviewer has a shell, so the shared prompt names the file to start from."""
    assert ".review-diff/pr.diff" in GPT_REPO_CONTEXT.read_text(encoding="utf-8")
    code = _code(_diff_step("codex-review.yml")["run"])
    assert code.index("rm -rf .review-diff") < code.index("PATCH=.review-diff/pr.diff")
    names = [str(s.get("name") or s.get("uses") or "") for s in _steps("codex-review.yml")]
    prefetch = names.index(LANE_STEPS["codex-review.yml"])
    assert prefetch < next(i for i, n in enumerate(names) if "configure-aws-credentials" in n)
    assert prefetch < names.index("GPT 6.2 review (discovery pass)")


# ── Security Scope builds the diff in a job that holds no credential ───────────


def _jobs(workflow: str) -> dict:
    return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]


def _pins(action: str, besides: str) -> set[str]:
    """The `uses:` pins of `action` in every workflow other than `besides`."""
    return {
        str(step.get("uses"))
        for path in WORKFLOWS.glob("*.yml")
        if path.name != besides
        for step in _steps(path.name)
        if str(step.get("uses") or "").startswith(f"{action}@")
    }


def test_the_scope_diff_job_holds_nothing_worth_reaching() -> None:
    jobs = _jobs(SCOPE_LANE)
    diff = jobs["diff"]
    assert diff["permissions"] == {"contents": "read"}
    assert "id-token" not in yaml.safe_dump(diff)
    assert diff["runs-on"] == jobs["validate"]["runs-on"]
    # A failed build must not red a run that never reads the diff.
    assert diff["continue-on-error"] is True
    steps = without_retries(diff["steps"])
    (checkout,) = [s for s in steps if "actions/checkout@" in str(s.get("uses") or "")]
    assert checkout["with"]["ref"] == _BASE_SHA_EXPR["same-repo"]
    assert checkout["with"]["persist-credentials"] is False
    (upload,) = [s for s in diff["steps"] if "actions/upload-artifact@" in str(s.get("uses"))]
    assert upload["with"]["name"] == SCOPE_ARTIFACT
    # Only a finished build uploads; a failed one leaves generate nothing to read.
    assert _diff_step(SCOPE_LANE)["id"] == "build"
    assert upload["if"] == "steps.build.outcome == 'success'"
    assert upload["with"]["path"] == "${{ runner.temp }}/authentic.patch"
    assert re.fullmatch(r"actions/upload-artifact@[0-9a-f]{40}", upload["uses"])
    assert upload["uses"] in _pins("actions/upload-artifact", SCOPE_LANE)
    code = _code(_diff_step(SCOPE_LANE)["run"])
    (call,) = [ln for ln in code if "python3 " in ln]
    assert '"$diff_base...$HEAD_SHA" > "$PATCH"' in call


def test_generate_reads_only_the_diff_the_diff_job_built() -> None:
    generate = _jobs(SCOPE_LANE)["generate"]
    assert generate["needs"] == "diff"
    # Skipped on a fork or Dependabot PR, or failed: generate still resolves the
    # scope and the override, as it does with nothing upstream.
    assert generate["if"] == "${{ !cancelled() }}"
    steps = generate["steps"]
    code = [ln for s in steps for ln in _code(s.get("run") or "")]
    assert [ln for ln in code if "git diff --no-color" in ln or "review_diff" in ln] == []
    (download,) = [
        s
        for s in steps
        if "actions/download-artifact@" in str(s.get("uses") or "")
        and (s.get("with") or {}).get("name") == SCOPE_ARTIFACT
    ]
    assert download["with"]["path"] == "${{ runner.temp }}"
    assert re.fullmatch(r"actions/download-artifact@[0-9a-f]{40}", download["uses"])
    assert download["uses"] in _pins("actions/download-artifact", SCOPE_LANE)
    for gate in (
        "steps.scope.outputs.in_scope == 'true'",
        "github.actor != 'dependabot[bot]'",
        "steps.human_override.outputs.active != 'true'",
    ):
        assert gate in download["if"], gate
    (check,) = [s for s in steps if s.get("name") == "Refuse an oversized or empty diff"]
    assert check["if"] == download["if"]
    assert check["env"]["PATCH"] == "${{ runner.temp }}/authentic.patch"
    check_code = _code(check["run"])
    assert any(f"-gt {REVIEW_DIFF_CAP} ]" in ln for ln in check_code)
    assert 'if [ ! -s "$PATCH" ]; then' in check_code
    names = [str(s.get("name") or s.get("uses") or "") for s in steps]
    creds = next(i for i, n in enumerate(names) if "configure-aws-credentials" in n)
    assert names.index(download["name"]) < names.index(check["name"]) < creds


@_real_git
def test_the_scope_lane_reads_a_rebased_branch_from_its_base_branch(tmp_path: Path) -> None:
    """A stale event `base.sha` puts no base-branch commit in the scope or the patch.

    The event's `base.sha` can be older than the commit a rebased branch sits on, and
    a three-dot range from it names every base commit in between as this change.
    Here one of those touched the security surface, which would put a docs-only pull
    request in scope and hand the reviewer a file it never changed.
    """
    origin = _Repo(tmp_path / "origin")
    stale = origin.commit({".github/scripts/review_diff.py": BUILDER.read_text(encoding="utf-8")})
    origin.commit({"src/kiro_crew/security/landed_on_main.py": "landed = 1\n"})
    origin.git("switch", "-q", "-c", "topic")
    head = origin.commit({"docs/rebased.md": "rebased\n"})
    # The lane's base checkout: every branch fetched, the event's base.sha checked out.
    work = tmp_path / "work"
    origin.git("clone", "-q", str(origin.path), str(work))
    origin.git("-C", str(work), "checkout", "-q", "--detach", stale)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    patch = tmp_path / "authentic.patch"
    env = {
        **origin.env,
        # The step's bare `python3` must reach a real interpreter, not a version-manager shim.
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "BASE_SHA": stale,
        "BASE_REF": "main",
        "HEAD_SHA": head,
        "FORCED": "false",
        "GITHUB_OUTPUT": str(output),
        "PATCH": str(patch),
        "RUNNER_TEMP": str(tmp_path),
    }
    scope = next(s for s in _steps(SCOPE_LANE) if s.get("name") == "Resolve review scope")
    steps = (_diff_step(SCOPE_LANE), scope)
    for step in steps:
        res = subprocess.run(
            ["bash", "-c", str(step["run"])],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert res.returncode == 0, (step["name"], res.stdout, res.stderr)
    assert output.read_text(encoding="utf-8").splitlines() == ["in_scope=false"]
    headers = [s.split("\n", 1)[0] for s in _sections(patch.read_text(encoding="utf-8"))]
    assert headers == ["diff --git a/docs/rebased.md b/docs/rebased.md"]
    # One range start for both, so the scope cannot skip what the patch shows.
    starts = [[ln for ln in _code(s["run"]) if ln.startswith("diff_base=")] for s in steps]
    assert len(starts[0]) == 1 and starts[0] == starts[1], starts


# ── media files: a code review is never sent a picture, a clip or its bytes ────

_MEDIA_STUB = "[review-diff] body omitted: {path} is an image, video or audio file"
#: Stubbed: each holds a NUL byte and is added at the head, except EDITED, which the
#: head modifies in place. SPACED holds " b/", so its header line cannot be split
#: into its two paths.
SHOT = "assets/shot.png"
REAL_CLIP = "assets/real.mp4"
LOUD = "assets/Demo.MOV"
SPACED = "assets/a b/c.png"
EDITED = "assets/edited.gif"
STUBBED_MEDIA = (SHOT, REAL_CLIP, LOUD, SPACED, EDITED)
#: Stubbed too, and named in its stub as git quotes it.
QUOTED_SHOT = "assets/naïve shot.png"
#: Added at the head with no NUL byte, so each keeps its body: plain text, bytes that
#: are not UTF-8, and Latin-1 source with an encoding declaration.
CLIP = "assets/clip.mp4"
PACKED = "assets/packed.webp"
LATIN1 = "assets/legacy.mp3"
#: Added at the head with a NUL byte on a security-relevant path (SENSITIVE_GLOBS and
#: the SCOPE-SURFACE array), so each keeps its body. The second holds " b/".
KEPT_MEDIA = ("src/kiro_crew/security/badge.png", "src/kiro_crew/security/a b/badge.png")
#: Renamed at the head onto a media name, from a security-relevant path and from an
#: ordinary one. One line is edited and a NUL byte is added past the first 8,000
#: bytes, where git's binary probe stops, so git renders the edit as text and only
#: the rename keeps the section whole.
RENAMED_TO_MEDIA = {
    "assets/check.webp": ".github/scripts/guard_check.py",
    "assets/notes.png": "docs/notes.txt",
}
#: Added at the head as text with a NUL byte past git's 8,000-byte binary probe, so git
#: renders text hunks and the section keeps its body.
LATE_NUL = "assets/late.png"
LATE_NUL_BODY = "".join(f"echo late_{i}\n" for i in range(1200)) + "\x00\n"
SVG = "assets/logo.svg"
APP = "src/app.py"
CLIP_BODY = "".join(f"clip_payload_{i}\n" for i in range(400))


def _renamed_bodies(source: str) -> tuple[str, str]:
    """`source` before and after its rename: line 7 edited and a NUL-bearing line added."""
    stem = Path(source).stem
    before = _lines(stem, 500)
    after = before.replace(f"\n{stem}_line_7 = 7\n", f"\n{stem}_line_7 = 70\n") + "tail\x00\n"
    return before, after


@pytest.fixture(scope="module")
def media_world(tmp_path_factory: pytest.TempPathFactory, mod) -> dict:
    repo = _Repo(tmp_path_factory.mktemp("review-diff-media") / "repo")
    bare = repo.commit({"README.md": "r\n"})
    renamed = {dest: _renamed_bodies(source) for dest, source in RENAMED_TO_MEDIA.items()}
    base_files: dict[str, str | bytes | None] = {
        rel: (ROOT / rel).read_text(encoding="utf-8") for rel in GATE_LISTS
    }
    base_files.update({APP: "one = 1\n", EDITED: b"GIF89a\x00one"})
    base_files.update({RENAMED_TO_MEDIA[dest]: before for dest, (before, _) in renamed.items()})
    base = repo.commit(base_files)
    head_files: dict[str, str | bytes | None] = {
        APP: "one = 1\ntwo = 2\n",
        SHOT: b"\x89PNG\r\n\x1a\n\x00\x00\x00pixels",
        REAL_CLIP: b"\x00\x00\x00 ftypisom",
        LOUD: b"\x00\x00\x00 ftypmov",
        SPACED: b"\x89PNG\x00spaced",
        EDITED: b"GIF89a\x00two",
        QUOTED_SHOT: b"\x89PNG\x00pixels",
        CLIP: CLIP_BODY,
        PACKED: b"RIFF" + bytes(range(0x80, 0x100)),
        LATIN1: b"# -*- coding: latin-1 -*-\n# caf\xe9\nguard = True\n",
        SVG: '<svg onload="run()"></svg>\n',
        LATE_NUL: LATE_NUL_BODY,
    }
    head_files.update({path: b"\x89PNG\x00badge" for path in KEPT_MEDIA})
    for dest, (_, after) in renamed.items():
        head_files[RENAMED_TO_MEDIA[dest]] = None
        head_files[dest] = after
    head = repo.commit(head_files)
    rng = f"{base}..{head}"
    raw = _rendered_patch(repo, mod, base, rng)
    built = mod.build(rng, base, cwd=str(repo.path), env=repo.env)
    return {
        "repo": repo,
        "bare": bare,
        "rng": rng,
        "raw": raw,
        # PACKED and LATIN1 are not UTF-8; surrogateescape keeps every byte comparable.
        "raw_text": raw.decode("utf-8", "surrogateescape"),
        "built": built.decode("utf-8", "surrogateescape"),
    }


@_real_git
class TestMediaFiles:
    @pytest.mark.parametrize("path", STUBBED_MEDIA)
    def test_a_media_file_with_a_nul_byte_keeps_its_header_and_a_stub_line(
        self, media_world: dict, path: str
    ) -> None:
        raw = _section(media_world["raw_text"], path)
        assert "\nBinary files " in raw, raw
        stub = _MEDIA_STUB.format(path=path)
        assert _section(media_world["built"], path) == "\n".join(_header(raw) + [stub]) + "\n"

    def test_a_path_git_quotes_is_named_as_git_prints_it(self, media_world: dict, mod) -> None:
        section = _section(media_world["built"], 'shot.png"')
        quoted = mod.quote_path(QUOTED_SHOT.encode("utf-8")).decode("ascii")
        assert section.rstrip("\n").endswith(_MEDIA_STUB.format(path=quoted)), section
        assert "pixels" not in section

    def test_a_nul_byte_past_gits_binary_probe_keeps_the_source(self, media_world: dict) -> None:
        """Git renders text hunks for it, so a stub would hide code behind a media name."""
        built = _section(media_world["built"], LATE_NUL)
        assert built == _section(media_world["raw_text"], LATE_NUL)
        assert "\n+echo late_0\n" in built and "Binary files" not in built, built

    @pytest.mark.parametrize("path", (CLIP, PACKED, LATIN1))
    def test_a_media_name_with_no_nul_byte_keeps_its_full_body(
        self, media_world: dict, path: str
    ) -> None:
        """A name alone never hides a line, UTF-8 or not."""
        built = _section(media_world["built"], path)
        assert built == _section(media_world["raw_text"], path)
        # The control: git renders each as a text hunk.
        assert "\n@@ " in built and "Binary files" not in built, built

    def test_a_plain_text_clip_keeps_every_line(self, media_world: dict) -> None:
        built = _section(media_world["built"], CLIP)
        assert built.count("\n+clip_payload_") == len(CLIP_BODY.splitlines())

    @pytest.mark.parametrize("path", KEPT_MEDIA)
    def test_a_media_file_on_a_security_relevant_path_keeps_its_body(
        self, media_world: dict, path: str
    ) -> None:
        built = _section(media_world["built"], path)
        assert built == _section(media_world["raw_text"], path)
        # Its bytes hold a NUL byte, so only the path keeps the body.
        assert f"\nBinary files /dev/null and b/{path} differ\n" in built

    @pytest.mark.parametrize("path", sorted(RENAMED_TO_MEDIA))
    def test_a_rename_onto_a_media_name_keeps_its_full_section(
        self, media_world: dict, path: str
    ) -> None:
        """Only a file added or modified on one path is media, so a moved guard is read."""
        built = _section(media_world["built"], path)
        assert built == _section(media_world["raw_text"], path)
        source = RENAMED_TO_MEDIA[path]
        stem = Path(source).stem
        # The control: git pairs it as a rename and renders the edit and the NUL as text.
        assert f"\nrename from {source}\nrename to {path}\n" in built, built
        assert f"\n+{stem}_line_7 = 70\n" in built and "\n+tail\x00\n" in built, built

    def test_the_first_line_counts_the_media_files(self, media_world: dict) -> None:
        first = media_world["built"].split("\n", 1)[0]
        assert first.startswith("[review-diff] 6 image, video or audio files below show only")

    def test_code_and_svg_keep_their_bodies(self, media_world: dict) -> None:
        built = media_world["built"]
        assert "+two = 2" in _section(built, APP)
        assert 'onload="run()"' in _section(built, SVG)

    def test_a_base_commit_without_the_gate_lists_omits_no_media_body(
        self, media_world: dict, mod
    ) -> None:
        # As with the deletion and catalog rules, no gate list means nothing is omitted.
        repo = media_world["repo"]
        got = mod.build(media_world["rng"], media_world["bare"], cwd=str(repo.path), env=repo.env)
        assert f"\nBinary files /dev/null and b/{SHOT} differ\n".encode("ascii") in got
        assert got == media_world["raw"]
