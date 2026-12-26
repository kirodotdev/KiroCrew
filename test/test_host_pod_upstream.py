"""The repository a host clones for ``ctx.hosts.pod``: the checkout's own upstream.

What is pinned: an upstream URL is accepted only as ``https://host/path`` (no userinfo),
``ssh://[user@]host/path`` or ``user@host:path``, with no password, token, option-like value,
shell character or other transport; the host job checks the very same patterns; an app sees
host and path only; the upstream is the remote the checkout tracks, else ``origin``, else
another, with its default branch from ``refs/remotes/<remote>/HEAD``; a checkout of the public
repository gets the canonical URL and ``main`` whatever its remote is called or spelled; and a
failed fetch says whether the host could not reach the upstream or was not allowed to read it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from host_pod_git_helpers import git as _git

from kiro_crew.cloud import ec2
from kiro_crew.cloud import host_pod_bundle as hb
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import host_pod_upstream as hpu

ALLOWED = [
    ec2.PUBLIC_REPO_URL,
    "https://git.example.test/team/fork.git",
    "https://git.example.test:8443/team/fork",
    "ssh://git@git.example.test/team/fork.git",
    "ssh://git.example.test:2222/srv/fork.git",
    "git@git.example.test:team/fork.git",
    "deploy@git.example.test:/srv/git/fork.git",
]
REFUSED = [
    "",
    "https://user:hunter2@git.example.test/x.git",
    "https://ghp_tokenvalue@git.example.test/x.git",
    "ssh://git:hunter2@git.example.test/x.git",
    "http://git.example.test/x.git",
    "git://git.example.test/x.git",
    "file:///srv/x.git",
    "/srv/x.git",
    "ext::sh -c touch% /tmp/pwned",
    "-oProxyCommand=touch /tmp/pwned",
    "--upload-pack=touch /tmp/pwned",
    "git@-oProxyCommand=x:path",
    "git@git.example.test:-path",
    "https://-git.example.test/x.git",
    "https://git.example.test/x.git?token=abc",
    "https://git.example.test/x.git#frag",
    "https://git.example.test/a b.git",
    "https://git.example.test/$(id).git",
    "https://git.example.test/x.git\n",
    "https://git.example.test/" + "a" * 300,
    "git.example.test:team/fork.git",
]


@pytest.mark.parametrize("url", ALLOWED)
def test_an_upstream_in_one_of_the_three_shapes_is_allowed(url) -> None:
    assert hpu.allowed(url) and hps.REPO.match(url) and job_mod.REPO_RE.match(url)


@pytest.mark.parametrize("url", REFUSED)
def test_an_upstream_with_a_credential_an_option_or_another_transport_is_refused(url) -> None:
    assert not hpu.allowed(url)
    assert not job_mod.REPO_RE.match(url)
    with pytest.raises(hps.ScriptRefused):
        hps.script("start", "x", "a" * 40, "github", "0", "0", "-", url, "-", "main")


OLDER_DEFAULT = "master"  # wokeignore:rule=master


@pytest.mark.parametrize("branch", ["main", OLDER_DEFAULT, "release/2.1", "dev_x"])
def test_a_default_branch_name_is_allowed(branch) -> None:
    assert hpu.branch_allowed(branch) and job_mod.BRANCH_RE.match(branch)


@pytest.mark.parametrize(
    "branch", ["", "-main", "a..b", "a//b", "main.lock", "main/", "main.", "a b", "$(id)"]
)
def test_a_branch_name_off_the_pattern_is_refused(branch) -> None:
    assert not hpu.branch_allowed(branch) and not job_mod.BRANCH_RE.match(branch)


def test_the_host_job_checks_the_same_patterns() -> None:
    assert job_mod.REPO_RE.pattern == hpu.UPSTREAM_PATTERN
    assert job_mod.BRANCH_RE.pattern == hpu.BRANCH_PATTERN


@pytest.mark.parametrize(
    ("url", "seen"),
    [
        (ec2.PUBLIC_REPO_URL, "github.com/kirodotdev/KiroCrew.git"),
        ("https://git.example.test:8443/team/fork", "git.example.test/team/fork"),
        ("ssh://deploy@git.example.test:2222/srv/fork.git", "git.example.test/srv/fork.git"),
        ("deploy@git.example.test:/srv/git/fork.git", "git.example.test/srv/git/fork.git"),
        ("https://user:hunter2@git.example.test/x.git", ""),
    ],
)
def test_an_app_sees_host_and_path_only(url, seen) -> None:
    assert hpu.shown(url) == seen


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("fatal: unable to access '...': Could not resolve host: git.example.test", "cannot reach"),
        ("ssh: connect to host git.example.test port 22: Connection timed out", "cannot reach"),
        ("fatal: Authentication failed for 'https://git.example.test/x.git/'", "not allowed"),
        ("git@git.example.test: Permission denied (publickey).", "not allowed"),
        ("remote: Repository not found.\nfatal: repository not found", "not allowed"),
        (
            "fatal: could not read Username for 'https://git.example.test': terminal prompts disabled",
            "not allowed",
        ),
        ("error: some other failure", ""),
    ],
)
def test_a_failed_fetch_says_why_when_git_does(text, reason) -> None:
    assert job_mod.fetch_reason(text) == reason


def test_the_fetch_failure_names_the_reason_and_the_host(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))

    def _run(argv: list, **_k: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, 128, "", "fatal: Could not resolve host: x")

    monkeypatch.setattr(job_mod, "run", _run)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.fetch("https://git.example.test/team/fork.git", "a" * 40, "", 10**12, "main")
    assert caught.value.code == "fetch_failed"
    assert caught.value.detail.startswith("cannot reach git.example.test: ")


# ── which remote is the upstream ──


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit and no remote yet."""
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox, "sandboxed_spawn_argv", lambda argv, mode, env=None: (argv, dict(env or {}), None)
    )
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "feature")
    (work / "a.txt").write_text("a\n", encoding="utf-8")
    _git(work, "add", "a.txt")
    _git(work, "commit", "-q", "-m", "a")
    return work


def _remote(work: Path, name: str, url: str, branch: str = "main", head: bool = False) -> None:
    _git(work, "remote", "add", name, url)
    _git(work, "update-ref", f"refs/remotes/{name}/{branch}", "HEAD")
    if head:
        _git(work, "symbolic-ref", f"refs/remotes/{name}/HEAD", f"refs/remotes/{name}/{branch}")


def test_the_public_repository_in_any_spelling_is_the_canonical_url_and_main(repo) -> None:
    _remote(repo, "mine", "https://git.example.test/team/fork.git")
    _remote(repo, "kc", "git@github.com:kirodotdev/KiroCrew.git")
    assert hb.upstream(str(repo)) == hpu.Upstream("kc", ec2.PUBLIC_REPO_URL, "main")


def test_the_tracked_remote_comes_before_origin_and_its_head_names_the_branch(repo) -> None:
    _remote(repo, "origin", "https://git.example.test/team/origin.git")
    _remote(repo, "team", "ssh://git@git.example.test/team/fork.git", "trunk", head=True)
    _git(repo, "config", "branch.feature.remote", "team")
    up = hb.upstream(str(repo))
    assert up == hpu.Upstream("team", "ssh://git@git.example.test/team/fork.git", "trunk")
    assert up.ref == "refs/remotes/team/trunk"


def test_origin_comes_before_the_others_and_the_older_default_counts(repo) -> None:
    _remote(repo, "aaa", "https://git.example.test/team/aaa.git")
    _remote(repo, "origin", "deploy@git.example.test:team/fork.git", OLDER_DEFAULT)
    assert hb.upstream(str(repo)).remote == "origin"
    assert hb.upstream(str(repo)).branch == OLDER_DEFAULT


def test_a_remote_whose_url_is_not_allowed_is_skipped_and_named_without_its_url(repo) -> None:
    _remote(repo, "origin", "https://user:hunter2@git.example.test/x.git")
    with pytest.raises(hb.BundleRefused) as caught:
        hb.upstream(str(repo))
    assert caught.value.code == hpu.UPSTREAM_NOT_ALLOWED and "hunter2" not in str(caught.value)
    _remote(repo, "other", "https://git.example.test/team/other.git")
    assert hb.upstream(str(repo)).remote == "other"


def test_a_remote_with_no_fetched_default_branch_is_not_an_upstream(repo) -> None:
    _git(repo, "remote", "add", "origin", "https://git.example.test/team/fork.git")
    with pytest.raises(hb.BundleRefused) as caught:
        hb.upstream(str(repo))
    assert caught.value.code == "no_public_base"


def test_a_remote_with_two_urls_is_read_as_its_first_the_one_git_fetches(repo) -> None:
    _git(repo, "remote", "add", "fork", "https://git.example.test/team/fork.git")
    _git(repo, "config", "--add", "remote.fork.url", "https://github.com/someone/mirror.git")
    assert hb._remote_urls(str(repo))["fork"] == "https://git.example.test/team/fork.git"


def test_a_remote_is_read_as_its_url_after_the_checkouts_rewrites(repo) -> None:
    # `git fetch` applies `url.<base>.insteadOf`, so the upstream is the rewritten URL.
    _git(repo, "remote", "add", "fork", "gh:team/fork.git")
    _git(repo, "config", "url.https://git.example.test/.insteadOf", "gh:")
    assert hb._remote_urls(str(repo))["fork"] == "https://git.example.test/team/fork.git"


def test_a_promisor_remote_keeps_the_case_of_its_name(repo) -> None:
    _git(repo, "remote", "add", "Upstream", "https://git.example.test/team/fork.git")
    _git(repo, "config", "remote.Upstream.promisor", "true")
    _git(repo, "config", "extensions.partialclone", "Upstream")
    assert hb.promisor_remotes(str(repo)) == ["Upstream"]
    assert "Upstream" in hb._remote_urls(str(repo))


def test_reading_a_checkout_never_fetches_from_a_promisor(tmp_path, monkeypatch) -> None:
    """A partial clone's missing object reads as missing; git contacts no remote for it."""
    import kiro_crew.sandbox as sb
    import kiro_crew.sandbox_rlimit as rl

    seen: list = []
    real = rl.popen_limited

    def _spy(argv, **kw):
        seen.append(kw["env"].get("GIT_NO_LAZY_FETCH"))
        return real(argv, **kw)

    monkeypatch.setattr(sb, "sandboxed_spawn_argv", lambda argv, _tier, env: (argv, env, None))
    monkeypatch.setattr(rl, "popen_limited", _spy)
    hb._git(str(tmp_path), "--version")
    assert seen == ["1"]
