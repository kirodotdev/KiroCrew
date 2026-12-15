"""The release worktree action: create one detached worktree at the newest
stable release the remote advertises.

Two layers of test:

* **Composition**, over a fake git layer (``runtime._run_cmd`` and the two backend SDK
  git helpers replaced): the action resolves the newest stable tag by
  SEMVER, checks out the commit the remote ADVERTISES for it, refuses an
  unadvertised or retracted tag, refuses a repo that declares a checkout filter,
  and cleans up a half-made worktree.
  These tests are in this module.

* **Real git**, driving ``create_release_worktree`` end to end against a local
  origin with direct (non-sandboxed) git runners that apply the SAME ``-c``
  overrides and ``--includes`` filter probe the gateway's strict-tier path does:
  a planted ``filter.<name>.smudge`` is refused and never runs, a ``post-checkout``
  hook does not run, and a clean repo lands detached on the tag's peeled commit.
  These tests are in ``test_dev_fleet_release_worktree_real_git.py``.

The one property a unit test cannot exercise -- that the checkout runs at the
gateway's STRICT tier, so ``~/.aws`` and an ``include.path`` pointing at it are
bind-masked from the git child wherever an OS sandbox backend runs it -- is pinned by
identity: the action uses the backend SDK's ``run_git_isolated``, the worktree route's
strict-tier runner looked up at call time, and its filter-refusing ``_checkout_filter``
through the backend SDK's ``checkout_filter_reason``, which answers with it at call time
(``test_the_checkout_uses_the_sdk_strict_git_runner``). Where that runner refuses for
want of the strict sandbox or of a trusted git, each local step runs through
``runtime._run_cmd`` at the strict tier instead, with the route runner's own switches
(``test_the_fallback_runs_the_route_runners_command_no_wider``), and only for those two
refusals (``test_only_a_missing_sandbox_or_git_takes_the_fallback``).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from dev_fleet_release_worktree_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _Completed,
    _default_agent_tier,
    _set_agent_tier,
)

from kiro_crew.apps.builtins.dev_fleet import release_worktree, repository, runtime
from kiro_crew.dashboard.handlers import worktree as dash_worktree
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_PEELED = "1" * 40  # the commit an annotated tag peels to -- what a checkout lands on
_TAGOBJ = "2" * 40  # the tag object's own oid (the non-peel ls-remote line)


_FALLBACK_PREFIX = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false"]


def _strict_unavailable(kind: str = "no_backend") -> Exception:
    """``run_git_isolated``'s refusal when the strict sandbox is not available on the
    host, as the pinned Kiro Crew raises it: that detail, the host's kind, no cause."""
    return release_worktree.SandboxUnavailableError(
        "this host has no OS sandbox backend to run git in at the strict tier, so no git "
        "was run",
        kind,
        release_worktree._NO_STRICT_BACKEND_DETAIL,
    )


class _FakeGit:
    """Records every git call the action makes and answers the reads it needs.

    ``runtime._run_cmd`` carries the network calls (ls-remote, fetch); ``run_git_isolated``
    carries the strict-tier local calls (the worktree-list probe, rev-parse, worktree
    add, symbolic-ref), and ``runtime._run_cmd`` again any of those ``_local_git`` sends
    there after a refusal it takes.
    Both are recorded so a test can assert that a refusal happened BEFORE a fetch or
    a checkout.
    """

    def __init__(
        self,
        *,
        tags: tuple[str, ...] = ("v0.5.0", "v0.10.0", "v0.9.0"),
        advertised: str | None = _PEELED,
        present_oid: str | None = _PEELED,
        add_rc: int = 0,
        add_exc: BaseException | None = None,
        fetch_rc: int = 0,
        detached: bool = True,
        worktrees: tuple[str, ...] = (),
        locked: tuple[str, ...] = (),
        list_rc: int = 0,
        times_out_on: str | None = None,
        add_loses_path: bool = False,
        remove_rc: int = 0,
        sandbox_missing_on: str | None = None,
        promisor: str = "",
        config_rc: int = 0,
        strict_refusal: BaseException | None = None,
        fallback: str = "refuse",
    ) -> None:
        self._tags = tags
        self._advertised = advertised  # peeled commit the confirm ls-remote returns
        self._present_oid = present_oid  # what rev-parse --verify answers (None => absent)
        self._add_rc = add_rc
        self._add_exc = add_exc  # raised from `worktree add` (a timeout / OS error)
        self._fetch_rc = fetch_rc
        self._detached = detached
        # Paths `git worktree list --porcelain` reports BESIDE the primary checkout,
        # for the basename probe. Default: none, so only the primary exists.
        self._worktrees = worktrees
        self._locked = locked  # of those, the ones `git worktree list` reports as locked
        self._list_rc = list_rc  # the exit status of that listing (non-zero => unreadable)
        # A local step ("worktree-list", "promisor" or "verify") whose git
        # `run_git_isolated` reports as timed out.
        self._times_out_on = times_out_on
        # The add refuses because another writer took the path after the claim and
        # populated it: git exits non-zero and leaves that writer's tree in place.
        self._add_loses_path = add_loses_path
        self._remove_rc = (
            remove_rc  # the exit status of `git worktree remove` (non-zero => refused)
        )
        # The one step that meets a missing sandbox: a network step (see `_step`) gets
        # `_run_cmd`'s no-sandbox refusal; a local step ("worktree-list", "promisor",
        # "verify", "add" or "readback") gets `run_git_isolated`'s, and then, through
        # `_local_git`, `_run_cmd`'s (a host with no backend and no opt-in).
        self._sandbox_missing_on = sandbox_missing_on
        # What every local step's `run_git_isolated` raises, once it is recorded.
        self._strict_refusal = strict_refusal
        # How `_run_cmd` answers a local step `_local_git` sends it: "refuse" (no sandbox
        # backend and no opt-in), "run" (a backend, or the operator's opt-in: the step's
        # usual answer) or "unresolved" (no git in the app's own lookup either).
        self._fallback = fallback
        # What `git config --list -z` prints: NUL-ended `key\nvalue` entries, of which only
        # the promisor keys matter. Empty is a clone with none set (a full clone).
        self._promisor = promisor
        self._config_rc = config_rc  # the exit status of that listing (non-zero => unreadable)
        self.run_cmd_calls: list[list[str]] = []
        self.run_cmd_modes: list[str | None] = []  # the `mode=` each network call ran at
        self.kwargs_by_step: dict[str, list[dict[str, Any]]] = {}  # every call's keywords
        self.run_git_calls: list[list[str]] = []
        # The calls (as recorded, without the flag) that ran with `--no-replace-objects`.
        self.no_replace_calls: list[list[str]] = []
        # Every local step as `run_git_isolated` was asked for it, and as `_run_cmd` got it.
        self.local_calls: list[tuple[list[str], str]] = []
        self.fallback_calls: list[tuple[list[str], str]] = []

    @staticmethod
    def _step(cmd: list[str]) -> str:
        """Which ``_run_cmd`` network step *cmd* is: either ls-remote read, or the fetch."""
        if "ls-remote" in cmd:
            return "list" if "--refs" in cmd else "confirm"
        return "fetch" if "fetch" in cmd else "other"

    def _porcelain(self) -> str:
        """``git worktree list --porcelain`` for the primary plus ``self._worktrees``."""
        paths = ("/fleet/primary-checkout", *self._worktrees)
        blocks = []
        for i, path in enumerate(paths):
            head = "branch refs/heads/main" if i == 0 else "detached"
            lock = "locked initializing\n" if path in self._locked else ""
            blocks.append(f"worktree {path}\nHEAD {'a' * 40}\n{head}\n{lock}")
        return "\n".join(blocks) + "\n"

    def _run_fallback(self, cmd: list[str], kw: dict[str, Any]) -> tuple[int, str, str]:
        """``_run_cmd``'s answer to a local step ``_local_git`` sent it."""
        self.fallback_calls.append((list(cmd), str(kw.get("cwd"))))
        self.kwargs_by_step.setdefault("local", []).append(dict(kw))
        if self._fallback == "refuse":
            return -1, "", "sandbox unavailable: no OS sandbox backend"
        if self._fallback == "unresolved":
            return -1, "", f"{runtime._UNRESOLVED_TOOL_PREFIX}'git' in {runtime._TRUSTED_PATH}"
        args = cmd[len(_FALLBACK_PREFIX) :]
        if args[:2] == ["-c", "core.longpaths=true"]:
            args = args[2:]
        proc = self._answer(args)
        return proc.returncode, proc.stdout, proc.stderr

    async def run_cmd(self, cmd: list[str], **_kw: Any) -> tuple[int, str, str]:
        if cmd[: len(_FALLBACK_PREFIX)] == _FALLBACK_PREFIX:
            return self._run_fallback(cmd, _kw)
        self.run_cmd_calls.append(list(cmd))
        step = self._step(cmd)
        self.kwargs_by_step.setdefault(step, []).append(dict(_kw))
        if step == self._sandbox_missing_on:
            # `_run_cmd`'s own wording when it refuses a step for want of an OS sandbox
            # backend (none exists, and unsandboxed execution is not permitted).
            return -1, "", "sandbox unavailable: no OS sandbox backend"
        self.run_cmd_modes.append(_kw.get("mode"))
        if step == "list":
            lines = [f"{'a'*40}\trefs/tags/{t}" for t in self._tags]
            return 0, "\n".join(lines) + "\n", ""
        if step == "confirm":  # the advertised-commit confirm (direct + peel)
            if self._advertised is None:
                # The remote does not carry the tag: ls-remote exits 0, prints nothing.
                return 0, "", ""
            tag = next((c for c in cmd if c.startswith("refs/tags/") and "^{}" not in c), "")
            lines = [f"{_TAGOBJ}\t{tag}", f"{self._advertised}\t{tag}^{{}}"]
            return 0, "\n".join(lines) + "\n", ""
        if step == "fetch":
            return (
                self._fetch_rc,
                "",
                ("" if self._fetch_rc == 0 else "fatal: Authentication failed"),
            )
        return 1, "", f"unexpected run_cmd argv: {cmd}"

    def _refuse_if_sandbox_missing(self, step: str) -> None:
        """``run_git_isolated``'s own signal when *step* is the one that meets a host with
        no OS sandbox backend: ``SandboxUnavailableError``, with no git started."""
        if self._sandbox_missing_on == step:
            raise _strict_unavailable()

    def run_git(self, args: list[str], cwd: str, **_kw: Any) -> _Completed:
        self.local_calls.append((list(args), str(cwd)))
        if self._strict_refusal is not None:
            raise self._strict_refusal
        return self._answer(list(args))

    def _answer(self, args: list[str]) -> _Completed:
        if args[:1] == ["--no-replace-objects"]:
            args = args[1:]
            self.no_replace_calls.append(list(args))
        self.run_git_calls.append(list(args))
        if args == ["worktree", "list", "--porcelain"]:
            if self._times_out_on == "worktree-list":
                raise subprocess.TimeoutExpired(
                    cmd="git worktree list", timeout=FALLBACK_TIMEOUT_SECS
                )
            self._refuse_if_sandbox_missing("worktree-list")
            if self._list_rc:
                return _Completed(self._list_rc, "", "fatal: cannot read worktree records")
            return _Completed(0, self._porcelain(), "")
        if args == ["config", "--list", "-z"]:
            if self._times_out_on == "promisor":
                raise subprocess.TimeoutExpired(cmd="git config", timeout=FALLBACK_TIMEOUT_SECS)
            self._refuse_if_sandbox_missing("promisor")
            if self._config_rc:
                return _Completed(self._config_rc, "", "fatal: bad config line 1")
            return _Completed(0, self._promisor, "")
        if args[:1] == ["rev-parse"] and "--verify" in args:
            if self._times_out_on == "verify":
                raise subprocess.TimeoutExpired(cmd="git rev-parse", timeout=FALLBACK_TIMEOUT_SECS)
            self._refuse_if_sandbox_missing("verify")
            if self._present_oid is None:
                return _Completed(1, "", "")
            return _Completed(0, self._present_oid + "\n", "")
        if args == ["rev-parse", "HEAD"]:
            self._refuse_if_sandbox_missing("readback")
            return _Completed(0, _PEELED + "\n", "")
        if args[:1] == ["symbolic-ref"]:
            return _Completed(1 if self._detached else 0, "", "")
        if args[:2] == ["worktree", "add"]:
            self._refuse_if_sandbox_missing("add")
            if self._add_exc is not None:
                raise self._add_exc
            if self._add_loses_path:
                (Path(args[-2]) / "theirs.txt").write_text("another writer's tree\n", "utf-8")
                return _Completed(128, "", f"fatal: '{args[-2]}' already exists")
            return _Completed(self._add_rc, "", "" if self._add_rc == 0 else "fatal: boom")
        if args[:2] == ["worktree", "remove"]:
            return _Completed(self._remove_rc, "", "" if not self._remove_rc else "fatal: busy")
        if args[:2] == ["worktree", "prune"]:
            return _Completed(0, "", "")
        return _Completed(1, "", f"unexpected run_git argv: {args}")

    def added_worktree_argv(self) -> list[str] | None:
        for a in self.run_git_calls:
            if a[:2] == ["worktree", "add"]:
                return a
        return None


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo path whose sibling ``release-channel-stable`` does not yet exist."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setattr(repository, "_repo", lambda: str(checkout))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    return str(checkout)


def _install(
    monkeypatch,
    fake: _FakeGit,
    *,
    filter_key: str = "",
    filter_raises: bool = False,
    filter_exc: BaseException | None = None,
):
    monkeypatch.setattr(runtime, "_run_cmd", fake.run_cmd)
    monkeypatch.setattr(release_worktree, "run_git_isolated", fake.run_git)

    def _filter(_root: str) -> str:
        if filter_raises:
            raise release_worktree.SandboxUnavailableError(
                "no sandbox backend", "no_backend", "no sandbox backend"
            )
        if filter_exc is not None:
            raise filter_exc
        return filter_key

    monkeypatch.setattr(release_worktree, "checkout_filter_reason", _filter)


def _shell_quoted(path: str) -> str:
    from kiro_crew.shell_quoting import shell_quoted

    return shell_quoted(path)


# composition
@pytest.mark.asyncio
async def test_creates_detached_at_the_advertised_peeled_commit_newest_by_semver(repo, monkeypatch):
    """v0.10.0 wins over v0.9.0 by semver (not string order), and the oid checked out
    is the peeled commit the remote advertises for it."""
    fake = _FakeGit()
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert got["version"] == "0.10.0"
    assert got["ref"] == "refs/tags/v0.10.0"
    assert got["oid"] == _PEELED
    assert os.path.basename(got["path"]) == "release-channel-stable"
    add = fake.added_worktree_argv()
    assert add is not None and "--detach" in add and add[-1] == _PEELED
    # Every local step that reads or checks out the release's objects ignores refs/replace.
    assert add in fake.no_replace_calls
    assert ["rev-parse", "HEAD"] in fake.no_replace_calls
    assert any("--verify" in c for c in fake.no_replace_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    [
        "v01.9.0",  # a leading zero, which no release carries
        "v\u0669.0.0",  # ARABIC-INDIC DIGIT NINE: a bare `\d` matches it and int() reads 9
        "v\uff11.0.0",  # FULLWIDTH DIGIT ONE: the same, in another script
        "v1234567890.0.0",  # a part longer than nine digits
    ],
)
async def test_a_tag_outside_the_ascii_release_shape_never_outranks_the_tip(
    repo, monkeypatch, other
):
    """Only ``vX.Y.Z`` with ASCII digits, no leading zero and at most nine digits per
    part names a release. Each tag here would sort above ``v0.5.0`` if it counted, so
    a checkout of ``0.5.0`` is what shows it was ignored."""
    fake = _FakeGit(tags=("v0.5.0", other))
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert got["version"] == "0.5.0"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "noise",
    [
        ("v" + "x" * 80,),
        tuple(f"vendor-{i}" for i in range(2100)),
    ],
    ids=["one-long-name", "many-names"],
)
async def test_a_tag_that_is_no_release_does_not_refuse_the_action(repo, monkeypatch, noise):
    """``refs/tags/v*`` also lists names that are no release. They are dropped before
    anything is counted or measured, so neither one long name nor a great many of them
    refuses the action; the network output cap is what bounds the listing."""
    fake = _FakeGit(tags=("v0.5.0", "v0.10.0", *noise))
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert got["version"] == "0.10.0"


@pytest.mark.parametrize(
    ("tag", "is_release"),
    [
        ("v0.0.0", True),
        ("v1.2.3", True),
        ("v10.20.30", True),
        ("v999999999.0.0", True),  # nine digits, the most a part may carry
        ("v1234567890.0.0", False),  # ten
        ("1.2.3", False),  # no "v"
        ("V1.2.3", False),
        ("v1.2", False),  # two parts
        ("v1.2.3.4", False),  # four
        ("v1..3", False),  # an empty part
        ("v1.2.", False),
        ("v01.2.3", False),  # a leading zero
        ("v1.2.03", False),
        ("v+1.2.3", False),  # int() reads these three; a release part does not
        ("v 1.2.3", False),
        ("v1_0.2.3", False),
        ("v\u0661.2.3", False),  # ARABIC-INDIC DIGIT ONE
        ("v1.2.3-rc.1", False),  # a prerelease
        ("v1.2.3\n", False),  # read whole: anything after the third part is no release
    ],
)
def test_a_release_tag_is_v_and_three_plain_ascii_parts(tag, is_release):
    """A release is ``v`` and exactly three dot-separated parts, each one to nine ASCII
    digits, either ``0`` or with no leading zero."""
    assert release_worktree.is_release_tag(tag) is is_release


@pytest.mark.asyncio
async def test_a_remote_with_no_stable_tag_is_unpublished_and_touches_nothing(repo, monkeypatch):
    fake = _FakeGit(tags=())
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "unpublished"
    assert not any("fetch" in c for c in fake.run_cmd_calls)
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_a_tag_the_confirm_no_longer_advertises_is_refused(repo, monkeypatch):
    """The list named it; the advertised-commit confirm returns nothing -> retracted
    between the two reads -> refuse, no fetch, no checkout."""
    fake = _FakeGit(advertised=None)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "unresolved"
    assert not any("fetch" in c for c in fake.run_cmd_calls)
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_a_commit_the_fetch_did_not_provide_is_a_provenance_mismatch(repo, monkeypatch):
    """The advertised oid is absent after the fetch (the remote served something else,
    or the tag moved): refuse rather than check out an unverified commit."""
    fake = _FakeGit(present_oid=None)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "provenance_mismatch"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_a_declared_checkout_filter_is_refused_before_fetch_or_checkout(repo, monkeypatch):
    fake = _FakeGit()
    _install(monkeypatch, fake, filter_key="filter.evil.smudge")
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "filter_declared"
    assert "filter.evil.smudge" in got["error"]
    assert not any("fetch" in c for c in fake.run_cmd_calls), "must refuse before fetching"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "promisor,partial",
    [
        ("remote.origin.promisor\ntrue\0", True),
        ("remote.origin.promisor\0", True),  # a key with no value is true in git
        ("remote.origin.promisor\n2\0", True),  # git reads any non-zero integer as true
        ("extensions.partialclone\norigin\0", True),
        ("core.bare\nfalse\0remote.Origin.promisor\ntrue\0", True),  # among other keys
        ("remote.origin.promisor\nfalse\0", False),  # a hydrated clone keeps the key
        ("remote.origin.promisor\nOff\0", False),
        ("remote.origin.promisor\n\0", False),  # an empty value is false in git
        ("alias.x\nfoo\nremote.origin.promisor\0", False),  # a value's newline is no key
        ("remote.origin.partialclonefilter\nblob:none\0", False),  # not a promisor key
    ],
)
async def test_a_partial_clone_is_refused_before_fetch_or_checkout(
    repo, monkeypatch, promisor, partial
):
    """A promisor remote in force makes the tag's files arrive lazily, from inside the
    checkout, so the clone is refused before any of it runs. The keys are matched exactly
    in the whole `git config --list -z` listing and read by value."""
    fake = _FakeGit(promisor=promisor)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    if not partial:
        assert got["ok"] is True, got
        return
    assert got["ok"] is False and got["code"] == "partial_clone", got
    assert not any("fetch" in c for c in fake.run_cmd_calls), "must refuse before fetching"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_an_unreadable_config_listing_fails_closed_before_fetch(repo, monkeypatch):
    """`git config --list` exits 0 whatever keys are set, so any other exit means the
    promisor keys could not be read: the clone is refused `git_failed`, never assumed full."""
    fake = _FakeGit(config_rc=1)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed", got
    assert "promisor config" in got["error"]
    assert not any("fetch" in c for c in fake.run_cmd_calls), "must refuse before fetching"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("length", "kept"),
    [(40, True), (64, True), (41, False), (50, False), (63, False), (39, False), (65, False)],
)
async def test_only_a_sha1_or_sha256_length_oid_is_read_from_the_advertisement(
    repo, monkeypatch, length, kept
):
    """git prints a sha1 (40 hex digits) or a sha256 (64) object id and no length in
    between, so a peel line whose oid has any other length names no commit and is
    skipped, leaving the tag line's own oid."""
    peel = "a" * length
    fake = _FakeGit(advertised=peel)
    _install(monkeypatch, fake)
    oid, err = await release_worktree.advertised_release_commit(repo, "v0.10.0", mode="standard")
    assert err is None
    assert oid == (peel if kept else _TAGOBJ)


@pytest.mark.asyncio
async def test_no_sandbox_backend_is_a_503_shaped_refusal(repo, monkeypatch):
    fake = _FakeGit()
    _install(monkeypatch, fake, filter_raises=True)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "sandbox_unavailable"


@pytest.mark.asyncio
async def test_the_gateway_probe_without_a_sandbox_is_the_same_refusal(repo, monkeypatch):
    """The filter probe is the backend SDK's ``checkout_filter_reason``, which turns the
    gateway's ``SandboxUnavailable`` into the SDK's ``SandboxUnavailableError``. The
    action answers that with the refusal the gateway's own class got, word for word,
    before anything is fetched or checked out."""
    fake = _FakeGit()
    monkeypatch.setattr(runtime, "_run_cmd", fake.run_cmd)
    monkeypatch.setattr(release_worktree, "run_git_isolated", fake.run_git)

    def _no_backend(*_a, **_kw):
        raise dash_worktree.SandboxUnavailable("no OS sandbox backend")

    monkeypatch.setattr(dash_worktree, "_run_git", _no_backend)
    got = await release_worktree.create_release_worktree()
    assert got == {"ok": False, "code": "sandbox_unavailable", "error": "no OS sandbox backend"}
    assert fake.added_worktree_argv() is None
    assert not any(c for c in fake.run_cmd_calls if fake._step(c) == "fetch")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step", ["list", "confirm", "worktree-list", "promisor", "fetch", "verify", "add", "readback"]
)
async def test_a_missing_sandbox_answers_sandbox_unavailable_on_every_step(repo, monkeypatch, step):
    """A host with no OS sandbox backend that does not permit unsandboxed execution answers
    ``sandbox_unavailable`` (the route's 503) whichever step meets it first -- either
    ls-remote read or the fetch (``_run_cmd``'s refusal), or a strict local step
    (``run_git_isolated`` refuses, and ``_local_git`` sends the step to ``_run_cmd``, which
    refuses too) -- with the same bare reason. Each local step catches the SDK's class, so
    none escapes as a 500. Nothing is left checked out: a refused add releases its claim,
    and a refused readback removes the tree this request's own add made."""
    fake = _FakeGit(sandbox_missing_on=step)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got == {"ok": False, "code": "sandbox_unavailable", "error": "no OS sandbox backend"}
    local = step in ("worktree-list", "promisor", "verify", "add", "readback")
    assert len(fake.fallback_calls) == (1 if local else 0), fake.fallback_calls
    dest = release_worktree.worktree_path(repo)
    removed = ["worktree", "remove", "--force", "--force", dest] in fake.run_git_calls
    if step in ("add", "readback"):
        assert fake.added_worktree_argv() is not None
        assert removed is (step == "readback")
        if step == "add":
            assert not Path(dest).exists(), "the claim was not released"
    else:
        assert fake.added_worktree_argv() is None
        assert not removed
    if step in ("list", "confirm", "worktree-list", "promisor"):
        assert not any(c for c in fake.run_cmd_calls if fake._step(c) == "fetch")


_NO_TRUSTED_GIT = "no git in the fixed system directories, so no git was run"


@pytest.mark.asyncio
async def test_no_git_in_the_fixed_folders_takes_the_apps_git_path(repo, monkeypatch):
    """``run_git_isolated`` raises ``FileNotFoundError`` when the fixed system folders hold
    no git, and the SDK's lookup agrees. Each local step then runs through ``_run_cmd``,
    whose own lookup finds the git the network steps already ran, and the worktree is
    created as before."""
    fake = _FakeGit(strict_refusal=FileNotFoundError(_NO_TRUSTED_GIT), fallback="run")
    _install(monkeypatch, fake)
    monkeypatch.setattr(release_worktree, "trusted_git_bin", lambda: None)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True and got["oid"] == _PEELED, got
    long_paths = ["-c", "core.longpaths=true"] if release_worktree.IS_WINDOWS else []
    assert fake.fallback_calls == [
        ([*_FALLBACK_PREFIX, *long_paths, *args], cwd) for args, cwd in fake.local_calls
    ]
    assert len(fake.fallback_calls) == 6


@pytest.mark.asyncio
async def test_no_git_in_the_fixed_folders_or_the_apps_lookup_refuses_before_the_fetch(
    repo, monkeypatch
):
    """The one host where a local step finds no git at all: neither the fixed folders nor
    the app's own lookup hold one, although the ls-remote reads found it (it went away
    between them). The first local step refuses ``git_failed`` with ``_run_cmd``'s
    reason -- never a 500 -- before anything is fetched or checked out."""
    fake = _FakeGit(strict_refusal=FileNotFoundError(_NO_TRUSTED_GIT), fallback="unresolved")
    _install(monkeypatch, fake)
    monkeypatch.setattr(release_worktree, "trusted_git_bin", lambda: None)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed", got
    assert runtime._UNRESOLVED_TOOL_PREFIX in got["error"]
    assert len(fake.fallback_calls) == 1
    assert not any(c for c in fake.run_cmd_calls if fake._step(c) == "fetch")
    assert not Path(release_worktree.worktree_path(repo)).exists()


@pytest.mark.asyncio
async def test_the_fallback_runs_the_route_runners_command_no_wider(repo, monkeypatch):
    """Where the strict sandbox is not available, each local step goes to ``_run_cmd`` as
    the same command the route's runner ran: in the same order and folder, the step's
    own argv after git, the ``core.hooksPath``/``core.fsmonitor`` pair and, on Windows,
    ``core.longpaths``; at the strict tier, which adds no credential helper; with the
    route's 120-second bound, ``GIT_TERMINAL_PROMPT=0`` and nothing else added to the
    environment; and with the sandboxed hook-name scan, which refuses on any error. The
    answer is the strict path's."""
    strict = _FakeGit()
    _install(monkeypatch, strict)
    want = await release_worktree.create_release_worktree()
    assert want["ok"] is True, want
    os.rmdir(release_worktree.worktree_path(repo))  # the fake's add leaves the empty claim

    fell_back = _FakeGit(strict_refusal=_strict_unavailable(), fallback="run")
    _install(monkeypatch, fell_back)
    got = await release_worktree.create_release_worktree()
    assert got == want
    long_paths = ["-c", "core.longpaths=true"] if release_worktree.IS_WINDOWS else []
    assert fell_back.local_calls == strict.local_calls
    assert len(strict.local_calls) == 6
    assert fell_back.fallback_calls == [
        ([*_FALLBACK_PREFIX, *long_paths, *args], cwd) for args, cwd in strict.local_calls
    ]
    for kw in fell_back.kwargs_by_step["local"]:
        assert kw.pop("env") == {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        kw.pop("cwd")
        assert kw == {
            "timeout": dash_worktree._GIT_TIMEOUT,
            "mode": "strict",
            "sandboxed_hook_scan": True,
        }
    assert "local" not in strict.kwargs_by_step


class _AsyncioSpy:
    """``asyncio`` for one module, recording each ``wait_for`` bound."""

    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def wait_for(self, aw: Any, timeout: float | None) -> Any:
        self.timeouts.append(timeout)
        return await asyncio.wait_for(aw, timeout)


@pytest.mark.asyncio
async def test_the_fallback_spawn_carries_no_helper_and_starts_limited(tmp_path, monkeypatch):
    """What the real ``runtime._run_cmd`` makes of a step ``_local_git`` sends it: git from
    the app's own lookup, the hook-name scan and the spawn both prepared at the strict
    tier, the scan run with that same git, no credential helper even where the install
    has one, ``PATH`` pinned, ``GIT_TERMINAL_PROMPT=0``, the resource-limited start, and
    the 120-second bound on the read."""
    # Named `git`: `_run_cmd` lists the hooks of a command whose program is git by name.
    git = str(tmp_path / "bin" / "git")
    scans: list[dict[str, Any]] = []
    preps: list[dict[str, Any]] = []
    starts: list[dict[str, Any]] = []

    def _refused(_args, _cwd, **_kw):
        raise _strict_unavailable()

    async def _scan(target, *, mode, env, git):
        scans.append({"target": target, "mode": mode, "git": git})
        return ["-c", "hook.demo.enabled=false"]

    async def _prepare(cmd, *, mode, env):
        preps.append({"cmd": list(cmd), "mode": mode, "env": dict(env)})
        return list(cmd), dict(env), None

    class _Proc:
        returncode = 0
        pid = 0

        async def communicate(self):
            return _PEELED.encode() + b"\n", b""

    async def _start(*cmd, **kw):
        starts.append({"cmd": list(cmd), **kw})
        return _Proc()

    spy = _AsyncioSpy()
    monkeypatch.setattr(release_worktree, "run_git_isolated", _refused)
    monkeypatch.setattr(runtime, "_trusted_bin", lambda name: git if name == "git" else None)
    monkeypatch.setattr(runtime, "git_hook_disable_args_async", _scan)
    monkeypatch.setattr(runtime, "sandboxed_argv_async", _prepare)
    monkeypatch.setattr(runtime, "create_subprocess_limited", _start)
    monkeypatch.setattr(runtime, "_GIT_TRUSTED_HELPERS", {"KC_TEST_CREDENTIAL_HELPER": "1"})
    monkeypatch.setattr(runtime, "asyncio", spy)

    proc = await release_worktree._local_git(["rev-parse", "HEAD"], str(tmp_path))
    assert (proc.returncode, proc.stdout) == (0, _PEELED + "\n")
    assert scans == [{"target": str(tmp_path), "mode": "strict", "git": git}]
    [prep] = preps
    long_paths = ["-c", "core.longpaths=true"] if release_worktree.IS_WINDOWS else []
    assert prep["cmd"] == [
        git,
        "-c",
        "hook.demo.enabled=false",
        *_FALLBACK_PREFIX[1:],
        *long_paths,
        "rev-parse",
        "HEAD",
    ]
    assert prep["mode"] == "strict"
    env = prep["env"]
    assert "KC_TEST_CREDENTIAL_HELPER" not in env
    assert env["PATH"] == runtime._TRUSTED_PATH
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert {k: env[k] for k in runtime._GIT_ENV_NEUTRALIZERS} == runtime._GIT_ENV_NEUTRALIZERS
    [start] = starts
    assert start["cmd"] == prep["cmd"] and start["cwd"] == str(tmp_path)
    assert spy.timeouts == [dash_worktree._GIT_TIMEOUT]


def _refusal_from_the_pinned_runner(monkeypatch, tmp_path, case: str) -> BaseException:
    """The raise the pinned Kiro Crew's real ``run_git_isolated`` makes on a host in
    *case*, built by patching only what it reads about the host."""
    from kiro_crew import platform_compat, sandbox
    from kiro_crew.apps import backend_sdk
    from kiro_crew.apps.backend_sdk import _platform

    monkeypatch.setattr(_platform, "ensure_context", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _tier: True)
    monkeypatch.setattr(sandbox, "unavailable_remedy", lambda: "")
    monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: str(tmp_path / "git"))
    if case in ("no_backend", "transient", "foreign_sandbox"):
        monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _tier: False)
        monkeypatch.setattr(sandbox, "unavailable_kind", lambda: case)
    elif case == "no_trusted_git":
        monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: None)
    elif case == "enclosing":
        monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: "standard")
    elif case == "runner_tier":
        monkeypatch.setattr(dash_worktree, "_SANDBOX_MODE", "standard")
    elif case == "launcher":

        def _launcher_refused(*_a, **_kw):
            raise dash_worktree.SandboxUnavailable("sandbox: unshare(NEWNS) failed: errno 1")

        monkeypatch.setattr(dash_worktree, "_run_git", _launcher_refused)
    with pytest.raises((release_worktree.SandboxUnavailableError, FileNotFoundError)) as raised:
        backend_sdk.run_git_isolated(["status"], str(tmp_path))
    return raised.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, falls_back",
    [
        ("no_backend", True),
        ("transient", True),
        ("foreign_sandbox", True),
        ("no_trusted_git", True),
        ("enclosing", False),
        ("launcher", False),
        ("runner_tier", False),
        ("timeout", False),
        ("os_enoent", False),
    ],
)
async def test_only_a_missing_sandbox_or_git_takes_the_fallback(
    repo, tmp_path, monkeypatch, case, falls_back
):
    """``_local_git`` sends a step to ``_run_cmd`` for two of ``run_git_isolated``'s raises
    only: the strict sandbox is not available (any kind the pinned gateway names for
    that), and no git is in the fixed folders. Each refusal is the pinned runner's own
    raise. Every other raise -- an enclosing sandbox at a looser tier, a launcher
    refusal, a runner at another tier, a timeout, a ``FileNotFoundError`` from the OS
    while a trusted git exists -- keeps its answer, and no step reaches ``_run_cmd``."""
    if case == "timeout":
        refusal: BaseException = subprocess.TimeoutExpired(["git"], dash_worktree._GIT_TIMEOUT)
    elif case == "os_enoent":
        refusal = FileNotFoundError(2, "No such file or directory", str(tmp_path / "gone"))
        monkeypatch.setattr(release_worktree, "trusted_git_bin", lambda: str(tmp_path / "git"))
    else:
        refusal = _refusal_from_the_pinned_runner(monkeypatch, tmp_path, case)
    assert release_worktree._takes_the_fallback(refusal) is falls_back
    fake = _FakeGit(strict_refusal=refusal, fallback="run")
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    if falls_back:
        assert got["ok"] is True, got
        assert len(fake.fallback_calls) == 6
        return
    assert not fake.fallback_calls
    if isinstance(refusal, release_worktree.SandboxUnavailableError):
        reason = runtime._redact(str(refusal))
        assert got == {"ok": False, "code": "sandbox_unavailable", "error": reason}
    else:
        assert got["ok"] is False and got["code"] == "git_failed", got


@pytest.mark.asyncio
async def test_every_network_step_engages_the_sandboxed_scan_and_the_output_cap(repo, monkeypatch):
    """The release path passes all three ``_run_cmd`` opt-ins on all three network steps
    -- the two ls-remote reads and the fetch -- so each runs at the install's own tier,
    and the local worktree-list probe runs strict through ``run_git_isolated``, never
    through ``_run_cmd``."""
    fake = _FakeGit()
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    network = [kw for step in ("list", "confirm", "fetch") for kw in fake.kwargs_by_step[step]]
    assert len(network) == 3
    for kw in network:
        assert kw.get("sandboxed_hook_scan") is True
        assert kw.get("max_output_bytes") == release_worktree._MAX_NETWORK_OUTPUT_BYTES
        assert kw.get("at_install_tier") is True
    assert ["worktree", "list", "--porcelain"] in fake.run_git_calls
    assert not any("worktree" in c for c in fake.run_cmd_calls)


@pytest.mark.asyncio
async def test_an_existing_destination_is_refused(repo, monkeypatch):
    (Path(repo).parent / release_worktree.WORKTREE_NAME).mkdir()
    fake = _FakeGit()
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "path_exists"
    assert not any("fetch" in c for c in fake.run_cmd_calls)


@pytest.mark.asyncio
async def test_a_worktree_under_the_same_name_elsewhere_is_refused_before_fetch(repo, monkeypatch):
    """A worktree already registered under the `release-channel-stable` basename at a
    DIFFERENT path owns the fleet-row identity this action would claim, so it refuses
    `name_taken` before the fetch -- `_dest_refusal`'s path-only check would miss it."""
    other = str(Path(repo).parent / "elsewhere" / release_worktree.WORKTREE_NAME)
    fake = _FakeGit(worktrees=(other,))
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "name_taken"
    assert release_worktree.WORKTREE_NAME in got["error"]
    assert not any("fetch" in c for c in fake.run_cmd_calls), "must refuse before fetching"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_the_registered_path_comparison_runs_off_the_event_loop(repo, monkeypatch):
    """`repository._same_path` resolves both paths, a stat per component that blocks in
    the kernel for as long as an NFS or FUSE mount takes to answer. On the gateway's one
    loop that stalls every session, so it runs on a worker thread, like the module's
    other filesystem checks."""
    loop_thread = threading.get_ident()
    threads: list[int] = []
    real_same_path = repository._same_path

    def _recording_same_path(a: str, b: str) -> bool:
        threads.append(threading.get_ident())
        return real_same_path(a, b)

    monkeypatch.setattr(repository, "_same_path", _recording_same_path)
    other = str(Path(repo).parent / "elsewhere" / release_worktree.WORKTREE_NAME)
    fake = _FakeGit(worktrees=(other,))
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["code"] == "name_taken"
    assert threads, "the registered path was never compared"
    assert loop_thread not in threads, "the path comparison ran on the event loop"


@pytest.mark.asyncio
@pytest.mark.parametrize("locked", [False, True])
async def test_a_record_left_at_the_reserved_path_is_refused_with_how_to_clear_it(
    repo, monkeypatch, locked
):
    """A `release-channel-stable` record at the reserved path ITSELF, with no directory
    there -- what a create killed mid-checkout leaves once the tree is deleted -- is
    refused `name_taken` before the fetch, naming the git command that clears it (an
    unlock first when git kept the add's lock). git would not add over it, and the
    cleanup's forced remove must only ever meet a record this request made."""
    dest = release_worktree.worktree_path(repo)
    fake = _FakeGit(worktrees=(dest,), locked=(dest,) if locked else ())
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "name_taken"
    assert "git worktree prune" in got["error"]
    assert ("git worktree unlock" in got["error"]) is locked
    assert not any("fetch" in c for c in fake.run_cmd_calls), "must refuse before fetching"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_an_unreadable_worktree_list_fails_closed_before_fetch(repo, monkeypatch):
    """The name check cannot clear a basename it could not read, so a listing that fails
    refuses `git_failed`, with git's reason, before the fetch and the checkout."""
    fake = _FakeGit(list_rc=128)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed"
    assert "cannot read worktree records" in got["error"]
    assert not any("fetch" in c for c in fake.run_cmd_calls), "must refuse before fetching"
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_a_failed_worktree_add_releases_only_the_claim(repo, monkeypatch):
    """A `worktree add` that exits non-zero has already removed what it created, so the
    action releases the directory it claimed and removes no worktree record."""
    fake = _FakeGit(add_rc=128)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed"
    assert not Path(release_worktree.worktree_path(repo)).exists(), "the claim was not released"
    assert not any(a[:2] == ["worktree", "remove"] for a in fake.run_git_calls)


@pytest.mark.asyncio
async def test_an_add_that_lost_the_path_to_another_writer_leaves_that_tree_alone(
    repo, monkeypatch
):
    """Another writer takes the claimed empty directory before this request's add runs;
    git then refuses this add and leaves the other tree in place. The action refuses and
    touches nothing of that writer's: no forced remove, and its file survives."""
    fake = _FakeGit(add_loses_path=True)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed"
    theirs = Path(release_worktree.worktree_path(repo)) / "theirs.txt"
    assert theirs.read_text(encoding="utf-8") == "another writer's tree\n"
    assert not any(a[:2] == ["worktree", "remove"] for a in fake.run_git_calls)


@pytest.mark.asyncio
async def test_a_tree_that_did_not_land_detached_is_removed(repo, monkeypatch):
    """The add succeeded, so the record is this request's own: a readback that finds the
    tree not detached at the resolved commit removes it and refuses."""
    fake = _FakeGit(detached=False)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed"
    dest = release_worktree.worktree_path(repo)
    assert ["worktree", "remove", "--force", "--force", dest] in fake.run_git_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["worktree-list", "filter", "promisor", "verify"])
async def test_a_local_step_that_cannot_complete_refuses_instead_of_raising(
    repo, monkeypatch, step
):
    """`run_git_isolated` raises when git times out or cannot be spawned. A local step before the
    checkout that meets that refuses `git_failed` -- it never escapes as a 500 -- and
    nothing is checked out."""
    timeout = subprocess.TimeoutExpired(cmd="git", timeout=FALLBACK_TIMEOUT_SECS)
    fake = _FakeGit(times_out_on=step if step != "filter" else None)
    _install(monkeypatch, fake, filter_exc=timeout if step == "filter" else None)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "git_failed", got
    assert fake.added_worktree_argv() is None


@pytest.mark.asyncio
async def test_a_racing_destination_claim_is_refused_without_clobbering(repo, monkeypatch):
    """The atomic `os.mkdir` claim: if the destination appears after `_dest_refusal`'s
    check but before the checkout, the mkdir fails and the action refuses `path_exists`
    WITHOUT running `worktree add` or cleanup -- so a tree a concurrent writer put at the
    reserved name is never force-removed. The race is real: the check passes, then a
    writer creates the directory, with a file in it that must survive."""
    fake = _FakeGit()
    _install(monkeypatch, fake)
    dest = Path(release_worktree.worktree_path(repo))
    passes = release_worktree._dest_refusal

    def _check_then_lose_the_race(repo_path: str, path: str):
        verdict = passes(repo_path, path)  # nothing there yet: the check passes
        dest.mkdir()
        (dest / "theirs.txt").write_text("a concurrent writer's tree\n", encoding="utf-8")
        return verdict

    monkeypatch.setattr(release_worktree, "_dest_refusal", _check_then_lose_the_race)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "path_exists"
    assert fake.added_worktree_argv() is None
    assert not any(a[:2] == ["worktree", "remove"] for a in fake.run_git_calls)
    assert (dest / "theirs.txt").read_text(encoding="utf-8") == "a concurrent writer's tree\n"


@pytest.mark.asyncio
async def test_a_worktree_add_timeout_removes_nothing_and_says_how_to_clear_it(repo, monkeypatch):
    """On a timeout the checkout may still be finishing, so a removal now would race it.
    The action removes nothing, refuses `git_failed` rather than escaping as a 500, and
    names the command that clears the tree once it stops."""
    fake = _FakeGit(
        add_exc=subprocess.TimeoutExpired(cmd="git worktree add", timeout=FALLBACK_TIMEOUT_SECS)
    )
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    dest = release_worktree.worktree_path(repo)
    assert got["ok"] is False and got["code"] == "git_failed"
    assert "may still be finishing" in got["error"]
    assert f"git worktree remove -f -f {_shell_quoted(dest)}" in got["error"]
    assert not any(
        a[:2] in (["worktree", "remove"], ["worktree", "prune"]) for a in fake.run_git_calls
    )
    assert Path(dest).is_dir(), "the timeout path must not touch the destination"


@pytest.mark.asyncio
async def test_a_refused_tree_git_cannot_remove_is_left_with_how_to_clear_it(repo, monkeypatch):
    """The readback refused a tree the add made, and git cannot remove it: nothing
    deletes the path by name -- a tree another writer put there would go with it -- so
    the tree stays and the refusal names the command that clears it."""
    fake = _FakeGit(detached=False, remove_rc=1)
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    dest = release_worktree.worktree_path(repo)
    assert got["ok"] is False and got["code"] == "git_failed"
    assert f"git worktree remove -f -f {_shell_quoted(dest)}" in got["error"]
    assert Path(dest).is_dir(), "the tree was deleted by path after git refused to remove it"
    assert ["worktree", "prune"] not in fake.run_git_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("add_rc", [0, 128])
async def test_a_cancel_mid_checkout_settles_the_transaction_before_it_unwinds(
    repo, monkeypatch, add_rc
):
    """A gateway restart cancels the request while `git worktree add` runs in its worker
    thread. The cancel must not unwind past the transaction: the checkout finishes, a
    success is read back and a failure's claim is released, `_CREATE_LOCK` stays held
    until then, and only after that does the cancellation propagate."""
    entered = threading.Event()
    proceed = threading.Event()
    fake = _FakeGit(add_rc=add_rc)
    _install(monkeypatch, fake)
    answer = fake.run_git

    def _held_add(args, cwd, **kw):
        if "worktree" in args and "add" in args:
            entered.set()
            assert proceed.wait(timeout=10), "the test never released the checkout"
        return answer(args, cwd, **kw)

    monkeypatch.setattr(release_worktree, "run_git_isolated", _held_add)
    task = asyncio.create_task(release_worktree.create_release_worktree())
    try:
        await async_wait_until(entered.is_set, describe=lambda: "the checkout never started")
        task.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done(), "the cancel unwound the request mid-checkout"
        assert release_worktree._CREATE_LOCK.locked(), "the lock was released mid-checkout"
    finally:
        proceed.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not release_worktree._CREATE_LOCK.locked()
    dest = release_worktree.worktree_path(repo)
    assert not any(a[:2] == ["worktree", "remove"] for a in fake.run_git_calls)
    if add_rc == 0:
        assert ["rev-parse", "HEAD"] in fake.run_git_calls, "the readback was skipped"
    else:
        assert not Path(dest).exists(), "the claim was not released"


@pytest.mark.asyncio
async def test_network_steps_run_at_standard_on_the_default_install(repo, monkeypatch):
    """``agent.sandbox = standard``: the two ls-remote reads and the fetch all run
    at ``standard``, unchanged from before -- the clamp is a no-op here."""
    fake = _FakeGit()
    _install(monkeypatch, fake)
    _set_agent_tier(monkeypatch, "standard")
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert fake.run_cmd_modes and all(m == "standard" for m in fake.run_cmd_modes)


@pytest.mark.asyncio
async def test_the_shipped_auto_default_reaches_the_network_steps_as_standard(repo, monkeypatch):
    """The shipped ``agent.sandbox`` default is the alias ``auto``. ``_run_cmd`` adds the
    credential-helper env only for the literal ``standard``, so the network steps must see
    the canonical name: every call runs at ``standard`` and a failed fetch carries no
    tier hint."""
    _set_agent_tier(monkeypatch, "auto")
    assert release_worktree._network_tier() == "standard"
    failing = _FakeGit(fetch_rc=128)
    _install(monkeypatch, failing)
    refused = await release_worktree.create_release_worktree()
    assert refused["ok"] is False and refused["code"] == "fetch_failed"
    assert "tier" not in refused["error"]
    fake = _FakeGit()
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert fake.run_cmd_modes and all(m == "standard" for m in fake.run_cmd_modes)


@pytest.mark.asyncio
async def test_network_steps_clamp_up_to_the_agent_tier_on_a_strict_install(repo, monkeypatch):
    """Option (a): on a ``strict`` install the network steps (ls-remote x2, fetch) clamp UP
    to ``strict`` instead of the hardcoded ``standard``, so no git child is less confined
    than an agent's own commands, within the scope ``release_worktree``'s module docstring
    states."""
    fake = _FakeGit()
    _install(monkeypatch, fake)
    _set_agent_tier(monkeypatch, "strict")
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert fake.run_cmd_modes and all(m == "strict" for m in fake.run_cmd_modes)


def test_the_network_tier_only_ever_clamps_up(monkeypatch):
    """The clamp is the backend SDK's ``stricter_sandbox_mode``: every tier of the
    gateway's strictness order comes out at ``standard`` or the tier itself, whichever
    is stricter, so the network steps are never less confined than the agent's tier."""
    from kiro_crew.apps import backend_sdk
    from kiro_crew.platform.governance import _ORDINAL_SCALES

    assert release_worktree.stricter_sandbox_mode is backend_sdk.stricter_sandbox_mode
    assert not hasattr(release_worktree, "sandbox_tiers"), "the private tier module is gone"
    scale = list(_ORDINAL_SCALES["sandbox"])
    assert "standard" in scale and "strict" in scale
    floor = scale.index("standard")
    for agent in scale:
        _set_agent_tier(monkeypatch, agent)
        got = release_worktree._network_tier()
        assert got in scale, (agent, got)
        assert scale.index(got) == max(scale.index(agent), floor), (agent, got)
        assert scale.index(got) >= scale.index(agent), f"{agent!r} was lowered to {got!r}"


@pytest.mark.asyncio
async def test_a_private_remote_unfetchable_at_a_stricter_tier_is_refused_with_a_worded_reason(
    repo, monkeypatch
):
    """The cost of the clamp, surfaced: at ``cc``/``strict`` credentials are withheld, so a
    private remote's fetch fails and the refusal names the tier and the cause rather than
    reporting a bare git error."""
    fake = _FakeGit(fetch_rc=128)
    _install(monkeypatch, fake)
    _set_agent_tier(monkeypatch, "strict")
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "fetch_failed"
    assert "strict" in got["error"] and "private remote" in got["error"]
    # A standard install gets no tier hint (credentials are present there).
    fake2 = _FakeGit(fetch_rc=128)
    _install(monkeypatch, fake2)
    _set_agent_tier(monkeypatch, "standard")
    got2 = await release_worktree.create_release_worktree()
    assert got2["ok"] is False and got2["code"] == "fetch_failed"
    assert "tier" not in got2["error"]


def test_the_checkout_uses_the_sdk_strict_git_runner(monkeypatch):
    """The property no unit test can run -- that the checkout masks ~/.aws and an
    include.path pointing at it -- is the STRICT tier's. Pin that the action uses
    exactly the backend SDK's ``run_git_isolated`` (the worktree route's strict-tier
    runner, looked up at call time) and the route's filter-refusing ``_checkout_filter``
    rather than a re-implementation, so that guarantee holds. The filter probe is
    reached through the backend SDK's ``checkout_filter_reason``, which answers with
    ``worktree.py``'s own verdict, looked up at call time."""
    from kiro_crew.apps import backend_sdk

    assert dash_worktree._SANDBOX_MODE == "strict"
    assert release_worktree.run_git_isolated is backend_sdk.run_git_isolated
    assert release_worktree.checkout_filter_reason is backend_sdk.checkout_filter_reason
    seen: list[str] = []

    def _verdict(root: str) -> str:
        seen.append(root)
        return "filter.gateway.smudge"

    monkeypatch.setattr(dash_worktree, "_checkout_filter", _verdict)
    assert release_worktree.checkout_filter_reason("/the/repo") == "filter.gateway.smudge"
    assert seen == ["/the/repo"]
