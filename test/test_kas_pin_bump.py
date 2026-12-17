"""scripts/kas_pin_bump.py: what the scheduled publish job's pin bump may write.

What these pin: the bump rewrites exactly the four pin constants of the real
``kas_pin.py`` and nothing else, refuses a pin file whose constants it cannot
find once each, and writes nothing unless the CDN serves the release's manifest
under its own version and every listed file at its recorded sha256.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_CDN = "https://cdn.example"


def _load():
    spec = importlib.util.spec_from_file_location(
        "kas_pin_bump", _REPO / "scripts" / "kas_pin_bump.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("kas_pin_bump", module)
    spec.loader.exec_module(module)
    return module


bump = _load()
_PIN_TEXT = (_REPO / "src" / "kiro_crew" / "acp" / "kas_pin.py").read_text(encoding="utf-8")
_NEW = {
    "version": "0.99.1-node22.30.0",
    "sha256": "a" * 64,
    # A revision no real pin carries, so all four lines differ from the real
    # kas_pin.py whatever AL2 suffix it pins (a pin of plain "-al2" made the
    # AL2 line an unchanged one).
    "al2_suffix": "-al2.99",
    "al2_sha256": "b" * 64,
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestRewrite:
    def test_changes_only_the_four_constant_lines(self):
        out = bump.rewrite(_PIN_TEXT, _NEW)
        assert bump.read_pin(out) == _NEW
        changed = [
            (a, b) for a, b in zip(_PIN_TEXT.splitlines(), out.splitlines(), strict=True) if a != b
        ]
        assert [b for _, b in changed] == [
            'KAS_PIN_VERSION = "0.99.1-node22.30.0"',
            f'KAS_PIN_MANIFEST_SHA256 = "{"a" * 64}"',
            'KAS_PIN_AL2_VERSION = f"{KAS_PIN_VERSION}-al2.99"',
            f'KAS_PIN_AL2_MANIFEST_SHA256 = "{"b" * 64}"',
        ]

    @pytest.mark.parametrize("name", sorted(bump.PATTERNS))
    def test_a_constant_missing_or_twice_is_refused(self, name):
        line = bump.PATTERNS[name].search(_PIN_TEXT).group(0)
        with pytest.raises(SystemExit):
            bump.read_pin(_PIN_TEXT.replace(line, "# gone"))
        with pytest.raises(SystemExit):
            bump.read_pin(_PIN_TEXT.replace(line, line + "\n" + line))


def _release(version: str) -> dict[str, bytes]:
    """url -> bytes for one published release with one engine and one Node file."""
    engine, node = b"engine-bytes", b"node-bytes"
    manifest = {
        "version": version,
        "platforms": {"linux-x64": {"file": "kas-linux-x64.tar.xz", "sha256": _sha(engine)}},
        "node": {
            "version": "22.30.0",
            "builds": {
                "linux-x64": {"file": "node-v22.30.0-linux-x64.tar.xz", "sha256": _sha(node)}
            },
        },
    }
    base = f"{_CDN}/kas/{version}"
    return {
        f"{base}/manifest.json": json.dumps(manifest).encode(),
        f"{base}/kas-linux-x64.tar.xz": engine,
        f"{base}/node-v22.30.0-linux-x64.tar.xz": node,
    }


@pytest.fixture
def served(monkeypatch):
    files: dict[str, bytes] = {}
    monkeypatch.setattr(bump.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(files[url]))
    return files


class TestCheckRelease:
    def test_returns_the_manifest_digest_once_every_file_matches(self, served):
        served.update(_release("0.99.1-node22.30.0"))
        raw = served[f"{_CDN}/kas/0.99.1-node22.30.0/manifest.json"]
        assert bump.check_release(_CDN, "0.99.1-node22.30.0") == _sha(raw)

    def test_a_file_serving_other_bytes_is_refused(self, served):
        served.update(_release("0.99.1-node22.30.0"))
        served[f"{_CDN}/kas/0.99.1-node22.30.0/kas-linux-x64.tar.xz"] = b"tampered"
        with pytest.raises(SystemExit, match="serves sha256"):
            bump.check_release(_CDN, "0.99.1-node22.30.0")

    def test_a_manifest_naming_another_version_is_refused(self, served):
        for url, data in _release("0.99.0-node22.30.0").items():
            served[url.replace("0.99.0-", "0.99.1-")] = data
        with pytest.raises(SystemExit, match="names version"):
            bump.check_release(_CDN, "0.99.1-node22.30.0")


def test_the_pr_body_carries_the_template_sections_and_the_issue():
    body = bump.pr_body(bump.read_pin(_PIN_TEXT), _NEW)
    template = (_REPO / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
    for heading in (line for line in template.splitlines() if line.startswith("## ")):
        if heading in ("## Screenshots / video", "## Sibling sweep", "## Pattern harvest"):
            continue
        assert heading in body.splitlines(), heading
    assert "**Goal:** Kiro Crew runs KAS engine release 0.99.1-node22.30.0" in body
    assert "\nPart of #20727\n" in body
    # The bot PR says it needs the fixture re-capture the floor test demands.
    assert "stays red until a person re-captures the bundle-route live fixtures" in body


class TestOpenPrResumes:
    """Every step is decided from the remote, so a rerun after a run that stopped
    anywhere finishes the job once, never twice, whatever this checkout holds."""

    @pytest.fixture
    def calls(self, monkeypatch, tmp_path):
        state = {"prs": {}, "pushed": set(), "base": _PIN_TEXT, "git": [], "gh": [], "commit": None}
        (tmp_path / bump.PIN_FILE).parent.mkdir(parents=True)

        def fake_git(*args, check=True):
            state["git"].append(args[0])
            rc, out = 0, ""
            if args[0] == "ls-remote":
                rc = 0 if args[-1] in state["pushed"] else 2
            elif args[0] == "show":
                out = state["base"]
            elif args[0] == "commit":
                state["commit"] = args
            return bump.subprocess.CompletedProcess(args, rc, out, "")

        monkeypatch.setattr(bump, "REPO", tmp_path)
        monkeypatch.setattr(bump, "_git", fake_git)
        monkeypatch.setattr(bump, "_prs_for", lambda branch: state["prs"].get(branch, []))
        state.update(create_err="", issue_comments="", posted=[], argv=[])

        def fake_run(cmd, **kw):
            state["gh"].append(cmd[:3])
            state["argv"].append(cmd)
            if cmd[1:3] == ["pr", "create"] and state["create_err"]:
                return bump.subprocess.CompletedProcess(cmd, 1, "", state["create_err"])
            out = ""
            if cmd[1] == "api":
                out = state["issue_comments"]
            elif cmd[1:3] == ["repo", "view"]:
                out = "kirodotdev/KiroCrew\n"
            elif cmd[1:3] == ["issue", "comment"]:
                state["posted"].append(cmd[cmd.index("--body") + 1])
            return bump.subprocess.CompletedProcess(cmd, 0, out, "")

        monkeypatch.setattr(bump.subprocess, "run", fake_run)
        return state

    def test_an_unpushed_bump_is_built_from_the_base_pushed_and_opened(self, calls, tmp_path):
        # Also the rerun after a push that failed: the local commit never counts.
        bump.open_pr(_NEW, "main")
        assert calls["git"] == [
            "show",
            "ls-remote",
            "checkout",
            "checkout",
            "add",
            "commit",
            "push",
        ]
        assert calls["gh"] == [["gh", "pr", "create"], ["gh", "pr", "comment"]]
        written = (tmp_path / bump.PIN_FILE).read_text(encoding="utf-8")
        assert written == bump.rewrite(_PIN_TEXT, _NEW)
        # Nothing else staged in the checkout rides along.
        assert calls["commit"][:2] == ("commit", "--only")
        assert calls["commit"][-2:] == ("--", str(bump.PIN_FILE))

    def test_a_pushed_branch_without_a_pr_gets_its_pr_and_no_second_commit(self, calls):
        calls["pushed"].add(bump.branch_for(_NEW))
        bump.open_pr(_NEW, "main")
        assert calls["git"] == ["show", "ls-remote"]
        assert calls["gh"] == [["gh", "pr", "create"], ["gh", "pr", "comment"]]

    def test_a_pr_in_any_state_ends_it(self, calls):
        calls["pushed"].add(bump.branch_for(_NEW))
        calls["prs"][bump.branch_for(_NEW)] = [{"number": 1, "state": "CLOSED"}]
        bump.open_pr(_NEW, "main")
        assert calls["git"] == [] and calls["gh"] == []

    def test_a_base_that_already_pins_the_target_ends_it(self, calls):
        calls["base"] = bump.rewrite(_PIN_TEXT, _NEW)
        bump.open_pr(_NEW, "main")
        assert calls["git"] == ["show"] and calls["gh"] == []

    def test_an_al2_only_revision_is_not_hidden_by_the_merged_first_pr(self, calls):
        calls["prs"][bump.branch_for(_NEW)] = [{"number": 1, "state": "MERGED"}]
        calls["base"] = bump.rewrite(_PIN_TEXT, _NEW)
        revision = dict(_NEW, al2_suffix="-al2.1")
        assert bump.branch_for(revision) != bump.branch_for(_NEW)
        bump.open_pr(revision, "main")
        assert calls["gh"] == [["gh", "pr", "create"], ["gh", "pr", "comment"]]

    def test_a_refused_pr_is_handed_to_a_person_once_per_branch(self, calls):
        calls["create_err"] = "GraphQL: GitHub Actions is " + bump.REFUSED + " (createPullRequest)"
        bump.open_pr(_NEW, "main")
        assert len(calls["posted"]) == 1
        note = calls["posted"][0]
        branch = bump.branch_for(_NEW)
        assert note.startswith(bump.hand_off_marker(branch))
        assert f"https://github.com/kirodotdev/KiroCrew/compare/main...{branch}?expand=1" in note
        # The next day's run finds the marker and posts nothing.
        calls["pushed"].add(branch)
        calls["issue_comments"] = note
        bump.open_pr(_NEW, "main")
        assert len(calls["posted"]) == 1

    def test_only_the_bot_s_own_comments_count_as_already_asked(self, calls):
        calls["create_err"] = bump.REFUSED
        bump.open_pr(_NEW, "main")
        api = next(c for c in calls["argv"] if c[1] == "api")
        assert f'select(.user.login == "{bump.HAND_OFF_AUTHOR}")' in api[api.index("--jq") + 1]

    def test_any_other_create_failure_fails_loud(self, calls):
        calls["create_err"] = "HTTP 502"
        with pytest.raises(SystemExit, match="gh pr create failed"):
            bump.open_pr(_NEW, "main")
        assert calls["posted"] == []


class TestNewestPublished:
    """The CDN cannot be listed, so the newest release is found by probing manifests."""

    @pytest.fixture
    def served(self, monkeypatch):
        live: set[str] = set()
        monkeypatch.setattr(bump, "_served", lambda cdn, version: version in live)
        return live

    def test_picks_the_newest_release_with_both_manifests_and_its_newest_al2(self, served):
        served.update(
            {
                "0.66.130-node22.23.4",
                "0.66.130-node22.23.4-al2",
                "0.66.140-node22.23.4",  # no AL2 release yet: skipped
                "0.66.135-node22.23.4",
                "0.66.135-node22.23.4-al2",
                "0.66.135-node22.23.4-al2.2",
                "0.66.150-node22.30.0",  # another Node: not this pin's
                "0.66.150-node22.30.0-al2",
            }
        )
        pin = {"version": "0.66.127-node22.23.4"}
        assert bump.newest_published(_CDN, pin) == (
            "0.66.135-node22.23.4",
            "0.66.135-node22.23.4-al2.2",
        )

    def test_reaches_into_the_next_minor(self, served):
        served.update({"0.67.0-node22.23.4", "0.67.0-node22.23.4-al2"})
        pin = {"version": "0.66.127-node22.23.4"}
        assert bump.newest_published(_CDN, pin) == ("0.67.0-node22.23.4", "0.67.0-node22.23.4-al2")

    def test_nothing_past_the_pin_is_none(self, served):
        served.update({"0.66.127-node22.23.4", "0.66.127-node22.23.4-al2.2"})
        assert bump.newest_published(_CDN, {"version": "0.66.127-node22.23.4"}) is None

    def test_a_missing_key_reads_as_not_served(self, monkeypatch):
        def urlopen(req, timeout):
            raise bump.urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

        monkeypatch.setattr(bump.urllib.request, "urlopen", urlopen)
        assert bump._served(_CDN, "0.66.128-node22.23.4") is False
