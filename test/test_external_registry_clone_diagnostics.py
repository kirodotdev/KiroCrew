"""What a failed registry clone tells the installer.

The credential-posture hint fires only for auth-shaped git output, the clone locale is
valid on the running platform, and failure shapes carry the sentence in ``error`` and
the slug in ``code``. Shared fixtures live in ``external_registry_helpers.py``.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from apps_registry_helpers import CommunicatedProc
from external_registry_helpers import _catalog_absent  # noqa: F401
from external_registry_helpers import _explicit_registry_execution_admission  # noqa: F401


class TestCloneFailureDiagnostics:
    """An index-originated clone failure says it ran credential-free; an owner one does not.

    The install banner renders ``result.error`` verbatim (AppDetailPage.tsx), so the
    sentence goes in ``error`` and the slug in ``code``.
    """

    @staticmethod
    def _fake_wrap_argv(argv, mode="standard", **_kwargs):
        return list(argv), None

    class _FailProc(CommunicatedProc):
        returncode = 128  # git clone failure

        async def communicate(self):
            return (b"fatal: could not read Username (no credentials)", None)

    @pytest.mark.asyncio
    async def test_index_originated_failure_explains_credential_posture(self, tmp_path):
        """index_originated=True + failed fresh clone → error carries the
        credential-posture explanation and the monorepo-recipe pointer; the
        machine slug is in ``code``."""
        import kiro_crew.apps.registry as reg

        git_url = "https://forge.example.com/owner/private-sibling.git"
        dest = tmp_path / "app-sources" / "myapp"

        async def _fake_create_subprocess(*args, **kwargs):
            # Fresh clone: dest is created by git, then git exits nonzero.
            dest.mkdir(parents=True, exist_ok=True)
            return self._FailProc()

        log_lines: list[str] = []
        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch("kiro_crew.apps.registry.wrap_argv", side_effect=self._fake_wrap_argv),
            patch("kiro_crew.apps.registry.cgroup_scope_argv", side_effect=lambda a: a),
            patch(
                "kiro_crew.apps.registry.create_subprocess_limited",
                side_effect=_fake_create_subprocess,
            ),
        ):
            err = await reg._git_clone_or_pull(
                git_url,
                "main",
                dest,
                log_lines,
                index_originated=True,
            )

        assert err is not None
        assert err["ok"] is False
        # Machine-stable slug is in `code`, NOT `error`.
        assert err["code"] == "git_clone_failed_no_credentials"
        human = err["error"]
        # The human text must NOT be the bare slug (which the banner would show).
        assert human != "git_clone_failed_no_credentials"
        assert human != "git clone failed"
        # It explains the cause (credential-free / withheld) and the remedy.
        low = human.lower()
        assert "credential" in low
        assert "registry" in low
        assert "docs/app-kit/publishing-guide.md" in human
        # No secret/identity material: only the owner's own registry/repo posture
        # is referenced, never the git URL, a token, or ssh identity.
        assert git_url not in human
        assert "ssh" not in low
        assert "token" not in low

    @pytest.mark.asyncio
    async def test_owner_designated_failure_has_no_misleading_hint(self, tmp_path):
        """index_originated=False + failed fresh clone → the bare
        ``git clone failed`` error, with NO credential-posture hint (the clone
        kept the ambient identity, so the hint would be wrong)."""
        import kiro_crew.apps.registry as reg

        git_url = "https://forge.example.com/owner/app.git"
        dest = tmp_path / "app-sources" / "myapp"

        async def _fake_create_subprocess(*args, **kwargs):
            dest.mkdir(parents=True, exist_ok=True)
            return self._FailProc()

        log_lines: list[str] = []
        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch("kiro_crew.apps.registry.wrap_argv", side_effect=self._fake_wrap_argv),
            patch("kiro_crew.apps.registry.cgroup_scope_argv", side_effect=lambda a: a),
            patch(
                "kiro_crew.apps.registry.create_subprocess_limited",
                side_effect=_fake_create_subprocess,
            ),
        ):
            err = await reg._git_clone_or_pull(
                git_url,
                "main",
                dest,
                log_lines,
                index_originated=False,
            )

        assert err is not None
        assert err["ok"] is False
        # Bare honest failure with NO credential-posture hint (the clone kept the
        # ambient identity, so the hint would be wrong). The body still carries
        # the machine-readable `code` (the non-2xx invariant in
        # docs/system-specs/common/code-style.md) — a bare slug
        # `git_clone_failed`, distinct from the credential-posture
        # `git_clone_failed_no_credentials`; the `error` sentence stays bare.
        assert err["error"] == "git clone failed"
        assert err["code"] == "git_clone_failed"
        assert err["code"] != "git_clone_failed_no_credentials"
        assert "credential" not in err["error"].lower()


# Clone-failure diagnostics: the credential-posture hint fires only for auth-shaped
# git output (not a DNS blip or a typo'd branch), and no raw credential-bearing stderr
# reaches the banner.


class _FailingCloneProc(CommunicatedProc):
    """A clone subprocess that exits nonzero with *output* on its merged
    stdout/stderr stream (the real clone runs with ``stderr=STDOUT``)."""

    returncode = 1

    def __init__(self, output: bytes) -> None:
        self._output = output

    async def communicate(self):
        return (self._output, None)


async def _run_index_clone_failure(
    tmp_path,
    output: bytes,
    *,
    index_originated: bool = True,
    git_url: str = "https://github.com/acme/private-sibling.git",
):
    """Drive ``_git_clone_or_pull`` down the fresh-clone path to a nonzero exit
    whose merged output is *output*; return the result dict. ``index_originated``
    selects the confused-deputy (credential-free) posture path (True, default)
    vs the owner-designated path (False)."""
    from kiro_crew.apps import registry as reg

    def _fake_wrap_argv(argv, mode="standard", **_kwargs):
        return argv, None

    async def _fake_create(*args, **kwargs):
        return _FailingCloneProc(output)

    dest = tmp_path / "clone-dest"  # does not exist → fresh-clone path
    with (
        patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
        patch("kiro_crew.apps.registry.wrap_argv", side_effect=_fake_wrap_argv),
        patch("kiro_crew.apps.registry.cgroup_scope_argv", side_effect=lambda c: c),
        patch("kiro_crew.apps.registry.create_subprocess_limited", new=_fake_create),
    ):
        result = await reg._git_clone_or_pull(
            git_url,
            "main",
            dest,
            [],
            index_originated=index_originated,
        )
    return result


class TestIndexOriginatedCloneFailureHintIsGated:
    """The credential-posture remedy fires only when withheld credentials are a plausible cause."""

    @pytest.mark.asyncio
    async def test_auth_shaped_failure_keeps_the_posture_hint(self, tmp_path):
        result = await _run_index_clone_failure(
            tmp_path,
            b"remote: Permission denied to acme/private-sibling.\n"
            b"fatal: Authentication failed for 'https://github.com/acme/private-sibling.git/'\n",
        )
        assert result is not None and result["ok"] is False
        # Machine slug in `code`, never in the banner-rendered `error`.
        assert result["code"] == "git_clone_failed_no_credentials"
        assert "credentials are withheld" in result["error"]
        assert "Private app repos must live inside the registry repo" in result["error"]
        # A definite auth failure is NOT softened to "a likely cause".
        assert "a likely cause" not in result["error"]

    @pytest.mark.asyncio
    async def test_dns_failure_drops_the_posture_hint(self, tmp_path):
        result = await _run_index_clone_failure(
            tmp_path,
            b"fatal: unable to access 'https://github.com/acme/private-sibling.git/': "
            b"Could not resolve host: github.com\n",
        )
        assert result is not None and result["ok"] is False
        # The misleading remedy MUST NOT fire for a network failure.
        assert result.get("code") != "git_clone_failed_no_credentials"
        assert "Private app repos must live inside the registry repo" not in result["error"]
        assert "credentials are withheld" not in result["error"]
        # The honest, redacted (constant) failure class is surfaced instead.
        assert result["code"] == "git_clone_failed"
        assert result["error"] == (
            "Git clone failed: host could not be resolved; "
            "check your network and proxy settings (HTTPS_PROXY, NO_PROXY)."
        )

    @pytest.mark.asyncio
    async def test_typoed_branch_failure_drops_the_posture_hint(self, tmp_path):
        result = await _run_index_clone_failure(
            tmp_path,
            b"fatal: Remote branch nonexistent-branch not found in upstream origin\n",
        )
        assert result is not None and result["ok"] is False
        assert result.get("code") != "git_clone_failed_no_credentials"
        assert "credentials are withheld" not in result["error"]
        assert result["code"] == "git_clone_failed"
        assert result["error"] == "Git clone failed: the requested branch does not exist."

    @pytest.mark.asyncio
    async def test_repository_not_found_is_posture_possible_softened(self, tmp_path):
        # Ambiguous on an auth-gated forge: keep the hint, softened.
        result = await _run_index_clone_failure(
            tmp_path,
            b"remote: Repository not found.\n"
            b"fatal: repository 'https://github.com/acme/private-sibling.git/' not found\n",
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed_no_credentials"
        assert "a likely cause is that owner credentials are withheld" in result["error"]

    @pytest.mark.asyncio
    async def test_unrecognized_failure_returns_bare_honest_message(self, tmp_path):
        result = await _run_index_clone_failure(tmp_path, b"fatal: something weird happened\n")
        assert result is not None and result["ok"] is False
        assert result.get("code") not in ("git_clone_failed_no_credentials",)
        assert result["error"] == "git clone failed"
        assert "credentials are withheld" not in result["error"]
        # non-2xx-body-carries-code: the bare fallback still carries the slug when no
        # failure class is recognized (docs/system-specs/common/code-style.md).
        assert result["code"] == "git_clone_failed"

    @pytest.mark.asyncio
    async def test_local_unwritable_destination_drops_the_posture_hint(self, tmp_path):
        # auth-marker-precision: a LOCAL filesystem failure — an unwritable
        # clone destination — emits git's own `Permission denied` errno text
        # with NO method parenthetical. It has nothing to do with withheld
        # remote credentials, so the credential-posture remedy MUST NOT fire; a bare
        # `permission denied` marker would match this local errno.
        result = await _run_index_clone_failure(
            tmp_path,
            b"fatal: could not create work tree dir "
            b"'/read-only/clone-dest': Permission denied\n",
        )
        assert result is not None and result["ok"] is False
        assert result.get("code") != "git_clone_failed_no_credentials"
        assert "Private app repos must live inside the registry repo" not in result["error"]
        assert "credentials are withheld" not in result["error"]
        # An unrecognized (non-auth, non-classified) failure falls open to the
        # honest bare message — never a false posture hint.
        assert result["code"] == "git_clone_failed"
        assert result["error"] == "git clone failed"

    @pytest.mark.asyncio
    async def test_ssh_publickey_refusal_keeps_the_posture_hint(self, tmp_path):
        # A genuine REMOTE SSH credential refusal carries the method
        # parenthetical (`Permission denied (publickey).`) that a local errno
        # never has, so it is still classified auth-shaped and keeps the
        # posture hint. This is the true-positive control for the marker
        # tightening above.
        result = await _run_index_clone_failure(
            tmp_path,
            b"git@github.com: Permission denied (publickey).\n"
            b"fatal: Could not read from remote repository.\n",
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed_no_credentials"
        assert "credentials are withheld" in result["error"]
        assert "Private app repos must live inside the registry repo" in result["error"]

    @pytest.mark.asyncio
    async def test_ssh_refusal_with_publickey_listed_second_keeps_the_posture_hint(self, tmp_path):
        # A server that lists keyboard-interactive before publickey refuses
        # the credential-free clone the same way, so it gets the same hint.
        result = await _run_index_clone_failure(
            tmp_path,
            b"git@git.example.com: Permission denied (keyboard-interactive,publickey).\n"
            b"fatal: Could not read from remote repository.\n",
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed_no_credentials"
        assert "Private app repos must live inside the registry repo" in result["error"]

    def test_permission_denied_marker_is_remote_ssh_specific(self):
        # Unit-level pin on the classifier verdict (never on git argv): the
        # `permission denied` auth marker fires ONLY on the SSH method-list
        # forms, never on a bare local-FS errno. This is the property the
        # end-to-end tests above exercise, asserted directly on the boolean.
        from kiro_crew.apps import registry as reg

        # Local FS errno forms — every one must fall open (not auth-shaped).
        assert (
            reg._git_output_is_auth_shaped(
                "fatal: could not create work tree dir '/x': Permission denied"
            )
            is False
        )
        assert reg._git_output_is_auth_shaped("error: open('/x'): Permission denied") is False
        assert (
            reg._git_output_is_auth_shaped("[Errno 13] Permission denied: '/x' (read-only)")
            is False
        )
        assert reg._git_output_is_auth_shaped("Permission denied (os error 13)") is False
        assert reg._git_output_is_auth_shaped("Permission denied ()") is False
        assert reg._git_output_is_auth_shaped("Permission denied (13)") is False
        # Remote SSH refusal forms — every method list must stay auth-shaped.
        assert reg._git_output_is_auth_shaped("git@host: Permission denied (publickey).") is True
        assert reg._git_output_is_auth_shaped("Permission denied (publickey,password).") is True
        assert (
            reg._git_output_is_auth_shaped("Permission denied (publickey,keyboard-interactive).")
            is True
        )
        # The server lists its methods in its own order, so publickey need
        # not come first, and a server may not offer publickey at all.
        assert (
            reg._git_output_is_auth_shaped(
                "git@git.example.com: Permission denied (keyboard-interactive,publickey)."
            )
            is True
        )
        assert (
            reg._git_output_is_auth_shaped("Permission denied (gssapi-with-mic,password).") is True
        )
        # fail-open-direction-pinned: a phrasing the allowlist does not
        # recognize returns False (falls open to the honest bare message), so a
        # future git rewording drops the posture hint rather than fabricating
        # one — the safe direction for a version-sensitive substring allowlist.
        assert reg._git_output_is_auth_shaped("fatal: some future git wording") is False

    def test_ssh_method_list_must_be_well_formed_and_closed(self):
        # The method list is a comma-separated run of names closed by `)`:
        # an empty name, an unclosed list or a stray character is not one.
        from kiro_crew.apps import registry as reg

        assert reg._git_output_is_auth_shaped("Permission denied (publickey,).") is False
        assert reg._git_output_is_auth_shaped("Permission denied (,publickey).") is False
        assert reg._git_output_is_auth_shaped("Permission denied (publickey,,password).") is False
        assert reg._git_output_is_auth_shaped("Permission denied (publickey") is False
        assert reg._git_output_is_auth_shaped("Permission denied (public key).") is False
        # A refusal that follows a rejected candidate is still found, also
        # when it begins inside that candidate's list.
        assert (
            reg._git_output_is_auth_shaped(
                "Permission denied (13)\ngit@host: Permission denied (publickey)."
            )
            is True
        )
        assert (
            reg._git_output_is_auth_shaped("permission denied (permission denied (publickey)")
            is True
        )

    def test_ssh_refusal_check_reads_repeated_prefixes_in_one_pass(self):
        # Many back-to-back unmatched prefixes are each rejected at their own
        # first space, so the verdict is reached without rescanning the rest.
        from kiro_crew.apps import registry as reg

        repeated = "permission denied (" * 40000
        assert reg._git_output_is_auth_shaped(repeated + "13)") is False
        assert reg._git_output_is_auth_shaped(repeated + "publickey)") is True

    @pytest.mark.asyncio
    async def test_owner_designated_clone_failure_body_carries_code(self, tmp_path):
        # The owner-designated (index_originated=False) path never runs the
        # credential-posture classifier: an unrecognized failure gets the bare
        # body, which must carry the machine-readable `code` too.
        result = await _run_index_clone_failure(
            tmp_path,
            b"fatal: something weird happened\n",
            index_originated=False,
        )
        assert result is not None and result["ok"] is False
        assert result["error"] == "git clone failed"
        assert result["code"] == "git_clone_failed"
        # The posture hint never fires off the owner-designated path.
        assert "credentials are withheld" not in result["error"]

    @pytest.mark.asyncio
    async def test_no_credential_bearing_stderr_reaches_the_banner(self, tmp_path):
        # A credential-bearing URL and an on-disk path in git's output must not
        # be echoed into the user-facing banner. The banner is derived from a
        # constant allowlist, never a slice of git output.
        secret_token = "ghp_SUPERSECRETTOKEN1234567890"
        secret_path = "/home/user/.ssh/id_rsa"
        result = await _run_index_clone_failure(
            tmp_path,
            (
                f"fatal: unable to access "
                f"'https://x-access-token:{secret_token}@github.com/acme/private-sibling.git/': "
                f"Could not resolve host: github.com\n"
                f"could not read private key from {secret_path}\n"
            ).encode(),
        )
        assert result is not None and result["ok"] is False
        banner = result["error"]
        assert secret_token not in banner
        assert secret_path not in banner
        assert "x-access-token" not in banner
        # Exact honest banner (not a bare substring of git output).
        assert banner == (
            "Git clone failed: host could not be resolved; "
            "check your network and proxy settings (HTTPS_PROXY, NO_PROXY)."
        )


_SSH_APP_URL = "ssh://git.example.com/acme/proxy-only-app.git"

# What git prints when ssh, run with no ssh config, cannot resolve a host name
# that only a ~/.ssh/config route (ProxyCommand, ProxyJump, Host alias) reaches.
_SSH_NAME_UNRESOLVED = (
    b"ssh: Could not resolve hostname git.example.com: Name or service not known\n"
    b"fatal: Could not read from remote repository.\n"
    b"\n"
    b"Please make sure you have the correct access rights\n"
    b"and the repository exists.\n"
)


class _ScriptedGitProc(CommunicatedProc):
    """A git subprocess that exits with *returncode* and prints *output*."""

    def __init__(self, returncode: int, output: bytes = b"") -> None:
        self.returncode = returncode
        self._output = output

    async def communicate(self):
        return (self._output, None)


def _assert_strict_ssh_route_refusal(result) -> None:
    assert result is not None and result["ok"] is False
    assert result["code"] == "git_clone_failed_strict_ssh_route"
    banner = result["error"]
    # It says why: the fetch ran in the strict sandbox, which hides ~/.ssh, so
    # neither the ssh config nor the agent applied.
    assert "strict sandbox, which hides ~/.ssh" in banner
    assert "~/.ssh/config" in banner
    assert "ssh-agent" in banner
    # And what the user can do instead.
    assert "kirocrew app install <dir>" in banner
    # ssh never reads the HTTP(S) proxy variables, so that hint would mislead.
    assert "HTTPS_PROXY" not in banner
    # A constant sentence: nothing from git's output or the URL reaches it.
    assert "git.example.com" not in banner
    assert "Name or service not known" not in banner


class TestStrictSshRouteRefusal:
    """A credential-free ssh fetch whose host did not resolve says it ran strict."""

    @pytest.mark.asyncio
    async def test_index_clone_of_an_unresolved_ssh_host_explains_the_strict_tier(self, tmp_path):
        result = await _run_index_clone_failure(
            tmp_path, _SSH_NAME_UNRESOLVED, git_url=_SSH_APP_URL
        )
        _assert_strict_ssh_route_refusal(result)

    @pytest.mark.asyncio
    async def test_pinned_index_fetch_of_an_unresolved_ssh_host_explains_the_strict_tier(
        self, tmp_path
    ):
        from kiro_crew.apps import registry as reg

        def _fake_wrap_argv(argv, mode="standard", **_kwargs):
            return argv, None

        async def _fake_create(*args, **kwargs):
            if "fetch" in args:
                return _ScriptedGitProc(128, _SSH_NAME_UNRESOLVED)
            return _ScriptedGitProc(0)

        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch("kiro_crew.apps.registry.wrap_argv", side_effect=_fake_wrap_argv),
            patch("kiro_crew.apps.registry.cgroup_scope_argv", side_effect=lambda c: c),
            patch("kiro_crew.apps.registry.create_subprocess_limited", new=_fake_create),
        ):
            result = await reg._git_clone_or_pull(
                _SSH_APP_URL,
                "main",
                tmp_path / "pinned-dest",
                [],
                index_originated=True,
                commit="a" * 40,
            )
        _assert_strict_ssh_route_refusal(result)

    @pytest.mark.asyncio
    async def test_index_pull_of_an_unresolved_ssh_host_explains_the_strict_tier(self, tmp_path):
        from kiro_crew.apps import registry as reg

        dest = tmp_path / "existing"
        (dest / ".git").mkdir(parents=True)

        def _fake_wrap_argv(argv, mode="standard", **_kwargs):
            return argv, None

        async def _fake_create(*args, **kwargs):
            # The update re-clones the checked URL; fail it with the
            # unresolved-host output.
            assert "clone" in args and _SSH_APP_URL in args
            return _ScriptedGitProc(1, _SSH_NAME_UNRESOLVED)

        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch("kiro_crew.apps.registry.wrap_argv", side_effect=_fake_wrap_argv),
            patch("kiro_crew.apps.registry.cgroup_scope_argv", side_effect=lambda c: c),
            patch("kiro_crew.apps.registry.create_subprocess_limited", new=_fake_create),
            patch.object(reg, "_clone_origin_url", new=AsyncMock(return_value=_SSH_APP_URL)),
            patch.object(reg, "_read_clone_branch", return_value="main"),
        ):
            result = await reg._git_clone_or_pull(
                _SSH_APP_URL, "main", dest, [], index_originated=True
            )
        _assert_strict_ssh_route_refusal(result)

    @pytest.mark.asyncio
    async def test_owner_designated_ssh_clone_keeps_the_plain_failure(self, tmp_path):
        # An owner-designated clone keeps the operator's ssh config and agent,
        # so the strict-tier explanation would be wrong there.
        result = await _run_index_clone_failure(
            tmp_path, _SSH_NAME_UNRESOLVED, git_url=_SSH_APP_URL, index_originated=False
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed"
        assert "strict" not in result["error"]

    @pytest.mark.asyncio
    async def test_index_ssh_auth_refusal_keeps_the_posture_hint(self, tmp_path):
        result = await _run_index_clone_failure(
            tmp_path,
            b"git@git.example.com: Permission denied (publickey).\n"
            b"fatal: Could not read from remote repository.\n",
            git_url=_SSH_APP_URL,
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed_no_credentials"

    def test_only_ssh_own_unresolved_name_line_is_matched(self):
        from kiro_crew.apps.registry_pipeline.git_targets import (
            _git_output_is_ssh_name_unresolved,
        )

        assert _git_output_is_ssh_name_unresolved(_SSH_NAME_UNRESOLVED.decode()) is True
        # The macOS resolver's wording after the same ssh prefix.
        assert (
            _git_output_is_ssh_name_unresolved(
                "ssh: Could not resolve hostname git.example.com: "
                "nodename nor servname provided, or not known"
            )
            is True
        )
        # libcurl's HTTPS name failure is a network problem, not an ssh route.
        assert (
            _git_output_is_ssh_name_unresolved(
                "fatal: unable to access 'https://github.com/acme/x.git/': "
                "Could not resolve host: github.com"
            )
            is False
        )
        # The phrase echoed inside another line (a URL, a server message) is not
        # ssh's own report.
        assert (
            _git_output_is_ssh_name_unresolved(
                "fatal: repository 'ssh://h/ssh: could not resolve hostname' not found"
            )
            is False
        )
        assert (
            _git_output_is_ssh_name_unresolved("remote: ssh: Could not resolve hostname x: y")
            is False
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("marker", "state", "names_the_grant"),
        [
            ({"_registry": "acme-index"}, "config row", True),
            ({"_catalog": True}, "config row", False),
            ({"_registry": "acme-index"}, "granted", False),
            ({"_registry": "acme-index"}, "build-pinned", False),
        ],
        ids=["grantable registry row", "catalog row", "granted registry", "build-pinned registry"],
    )
    async def test_only_a_grantable_registry_row_names_the_registry_trust_grant(
        self, tmp_path, monkeypatch, marker, state, names_the_grant
    ):
        # Settings > Security > Registry trust grants only a hand-added registry
        # that is not granted yet; every other row keeps the plain sentence.
        from types import SimpleNamespace

        from kiro_crew.apps import registry as reg
        from kiro_crew.apps.registry_pipeline import checkout, sources
        from kiro_crew.config.loader import _invalidate_config_cache, registry_trust_path

        index_repo = "https://git.example.test/team/apps-index.git"
        home = tmp_path / "kirocrew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        rows = [] if state == "build-pinned" else [{"name": "acme-index", "repo": index_repo}]
        (home / "config.json").write_text(json.dumps({"registries": rows}), encoding="utf-8")
        _invalidate_config_cache()
        pinned = [SimpleNamespace(name="acme-index", repo=index_repo, branch="main", trust="index")]
        monkeypatch.setattr(
            sources, "_pinned_registries", lambda: pinned if state == "build-pinned" else []
        )
        if state == "granted":
            registry_trust_path().write_text(
                json.dumps({"version": 1, "owner_trusted": [index_repo.removesuffix(".git")]}),
                encoding="utf-8",
            )

        postures: list[bool] = []

        async def _fake_clone_build(git_url, app_name, log_lines, branch="main", **kwargs):
            postures.append(kwargs["index_originated"])
            return checkout._strict_ssh_route_failure(
                _SSH_APP_URL, _SSH_NAME_UNRESOLVED.decode(), app_name
            )

        entry = {"name": "proxy-only-app", "repo": _SSH_APP_URL, "branch": "main", **marker}
        monkeypatch.setattr(reg, "get_registry_app", lambda n: entry)
        monkeypatch.setattr(reg, "app_admission_denied", lambda *a, **k: None)
        monkeypatch.setattr(reg, "git_unavailable_refusal", lambda _n: None)
        # The fresh-index confirmation fails, as it does when the index is unreadable.
        monkeypatch.setattr(reg, "_owner_tier_confirmed", AsyncMock(return_value=False))
        monkeypatch.setattr(reg, "_fetch_app_manifest", AsyncMock(return_value={}))
        monkeypatch.setattr(reg, "_clone_build_app", _fake_clone_build)
        try:
            result = await reg.install_from_registry("proxy-only-app")
        finally:
            _invalidate_config_cache()

        # The posture is unchanged: every row still clones credential-free.
        assert postures == [True]
        _assert_strict_ssh_route_refusal(result)
        banner = result["error"]
        # The manual clone stays the first suggestion.
        assert banner.startswith(checkout._STRICT_SSH_ROUTE_ERROR)
        if names_the_grant:
            assert "Settings > Security > Registry trust" in banner
            assert "your own git and ssh setup" in banner
            assert "install scripts" in banner
            assert "acme-index" not in banner
            assert "git.example.test" not in banner
        else:
            assert banner == checkout._STRICT_SSH_ROUTE_ERROR


# The lines ssh-transport git prints after any refusal from the far end.
_SSH_ACCESS_HELP = (
    b"fatal: Could not read from remote repository.\n"
    b"\n"
    b"Please make sure you have the correct access rights\n"
    b"and the repository exists.\n"
)
_SSH_READ_REFUSAL = (
    b"You (alice) do not have sufficient permissions to read from this repository\n"
    + _SSH_ACCESS_HELP
)
_NO_READ_ACCESS_ERROR = "Git clone failed: this account has no read access to the repository."


class TestCloneReadAccessRefusal:
    """A clone the git host refuses for want of read access says so; nearby failures do not."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("output", "index_originated", "error"),
        [
            pytest.param(_SSH_READ_REFUSAL, True, _NO_READ_ACCESS_ERROR, id="refusal-index-entry"),
            pytest.param(_SSH_READ_REFUSAL, False, _NO_READ_ACCESS_ERROR, id="refusal-owner-repo"),
            pytest.param(
                b"remote: " + _SSH_READ_REFUSAL,
                False,
                "git clone failed",
                id="refusal-on-a-remote-line",
            ),
            pytest.param(
                b"ERROR: Repository does not exist or you do not have permission to access it\n"
                + _SSH_ACCESS_HELP,
                False,
                "git clone failed",
                id="missing-or-no-permission",
            ),
            pytest.param(
                _SSH_NAME_UNRESOLVED,
                False,
                "git clone failed: could not reach the remote; "
                "check your network and proxy settings (HTTPS_PROXY, NO_PROXY)",
                id="host-not-found",
            ),
            pytest.param(
                b"git@git.example.com: Permission denied (publickey).\n" + _SSH_ACCESS_HELP,
                False,
                "git clone failed",
                id="ssh-key-refused",
            ),
        ],
    )
    async def test_only_a_read_access_refusal_is_named(
        self, tmp_path, output, index_originated, error
    ):
        result = await _run_index_clone_failure(
            tmp_path, output, git_url=_SSH_APP_URL, index_originated=index_originated
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed"
        assert result["error"] == error


class TestCloneLocaleIsPinnedForDeterministicClassifier:
    """deterministic-classifier-input: every clone env whose stderr feeds
    ``_git_output_is_auth_shaped`` pins ``LC_ALL`` so git emits deterministic
    English regardless of the operator's ``LANG``/``LC_ALL``. Without the pin, a
    credential-blocked owner on a non-English host would see git localize
    ``fatal: Authentication failed`` — the English-only marker allowlist would
    miss and the posture hint would silently vanish. We assert the deterministic
    PROPERTY (the pin on the constructed env), not a real non-English git."""

    def test_anonymous_git_env_pins_locale_over_operator_lang(self, monkeypatch):
        from kiro_crew.apps import registry as reg

        # Simulate a non-English operator host: LANG/LC_ALL are on os.environ
        # and pass through _SAFE_ENV_KEYS.
        monkeypatch.setenv("LANG", "de_DE.UTF-8")
        monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
        env = reg.anonymous_git_env()
        # LC_ALL is pinned to the C locale (wins over LANG and any LC_*), so
        # git's client-side messages are the classifier's known English.
        assert env["LC_ALL"] == reg._GIT_CLONE_LOCALE
        assert env["LC_ALL"] != "de_DE.UTF-8"
        # The pin does not weaken any credential suppression.
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert "SSH_AUTH_SOCK" not in env

    def test_minimal_env_does_not_pin_locale(self, monkeypatch):
        # The owner-designated (minimal_env) path is NOT read by the classifier,
        # so it must NOT pin the locale — pinning here would only degrade the
        # many other minimal_env subprocesses (pip installs, app backends, …),
        # and C.UTF-8 is invalid on macOS BSD libc. The operator's LANG/LC_ALL
        # pass through unchanged.
        from kiro_crew.apps import registry as reg

        monkeypatch.setenv("LANG", "ja_JP.UTF-8")
        monkeypatch.setenv("LC_ALL", "ja_JP.UTF-8")
        env = reg.minimal_env()
        assert env["LC_ALL"] == "ja_JP.UTF-8"

    def test_explicit_extra_still_overrides_the_pin(self, monkeypatch):
        # The pin is applied before *extra*, so an explicit caller override wins
        # (documented contract) — the pin is a default, not a lock.
        from kiro_crew.apps import registry as reg

        env = reg.anonymous_git_env(LC_ALL="en_US.UTF-8")
        assert env["LC_ALL"] == "en_US.UTF-8"

    def test_pinned_locale_makes_the_english_classifier_input_match(self):
        # The property the pin buys: with the locale pinned to C, git emits the
        # English phrasing the STRICT allowlist recognizes, so a genuinely
        # credential-blocked clone is classified auth-shaped. A localized
        # (e.g. German) rendering of the same failure would NOT match — which is
        # exactly why the env must force English before the classifier runs.
        from kiro_crew.apps import registry as reg

        english = "fatal: Authentication failed for 'https://github.com/acme/x.git/'"
        localized = "fatal: Authentifizierung fehlgeschlagen für 'https://github.com/acme/x.git/'"
        assert reg._git_output_is_auth_shaped(english) is True
        assert reg._git_output_is_auth_shaped(localized) is False

    @pytest.mark.asyncio
    async def test_index_clone_localized_auth_failure_gets_hint_after_pin(self, tmp_path):
        # End-to-end: the locale pin forces git to emit English, so the clone
        # output the classifier sees is the English phrasing (modeled here),
        # and a credential-blocked index-originated clone keeps the posture hint
        # on a non-English host. Fails at 2db0acd4 (no pin: git would localize
        # and the hint would vanish); passes after.
        from kiro_crew.apps import registry as reg

        captured: dict = {}

        def _fake_wrap_argv(argv, mode="standard", **_kwargs):
            return argv, None

        async def _fake_create(*args, **kwargs):
            captured["env"] = kwargs.get("env")
            return _FailingCloneProc(
                b"remote: Permission denied to acme/private-sibling.\n"
                b"fatal: Authentication failed for "
                b"'https://github.com/acme/private-sibling.git/'\n"
            )

        dest = tmp_path / "clone-dest"
        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch("kiro_crew.apps.registry.wrap_argv", side_effect=_fake_wrap_argv),
            patch("kiro_crew.apps.registry.cgroup_scope_argv", side_effect=lambda c: c),
            patch("kiro_crew.apps.registry.create_subprocess_limited", new=_fake_create),
        ):
            result = await reg._git_clone_or_pull(
                "https://github.com/acme/private-sibling.git",
                "main",
                dest,
                [],
                index_originated=True,
            )
        # The clone env carried the pin (the deterministic property).
        assert captured["env"]["LC_ALL"] == reg._GIT_CLONE_LOCALE
        # And the posture hint survived.
        assert result is not None and result["ok"] is False
        assert result["code"] == "git_clone_failed_no_credentials"
        assert "credentials are withheld" in result["error"]


class TestCloneLocaleIsPlatformValid:
    """``_GIT_CLONE_LOCALE`` is ``en_US.UTF-8`` on Darwin and ``C.UTF-8`` elsewhere.

    macOS libc lacks ``C.UTF-8``; an invalid ``LC_ALL`` falls to ASCII and non-ASCII
    git output raises ``UnicodeDecodeError``. Mirrors :mod:`kiro_crew.service.common`.
    """

    def test_pinned_locale_is_valid_for_the_running_platform(self):
        # The module-level constant, as resolved for THIS host, must be the
        # platform-appropriate value. Fails at 0e3001598 on macOS (the value was
        # the hardcoded, BSD-libc-invalid "C.UTF-8"); passes after the split.
        import sys

        from kiro_crew.apps import registry as reg

        expected = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
        assert reg._GIT_CLONE_LOCALE == expected
        # macOS never gets the BSD-libc-invalid C.UTF-8.
        if sys.platform == "darwin":
            assert reg._GIT_CLONE_LOCALE != "C.UTF-8"

    def test_locale_selection_is_platform_split_not_a_flat_literal(self, tmp_path):
        # Drive the selection logic on BOTH platforms without depending on the
        # host's real platform or a real non-English git: reload the registry with
        # sys.platform set and read the resolved constant. A flat "C.UTF-8" literal
        # would stay "C.UTF-8" under the darwin reload.
        #
        # The reload runs in a child interpreter. A reload of the registry facade
        # reloads every owner, so every function in the family becomes a new
        # object, while modules outside the family (the security handlers among
        # them) keep the old ones. In this worker that split makes a later first
        # import of ``kiro_crew.dashboard.handlers.security`` refuse its mirror.
        import json
        import os
        import subprocess
        import sys
        from pathlib import Path

        from kiro_crew.subprocess_utf8 import UTF8_TEXT
        from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

        probe = (
            "import importlib, json, sys\n"
            "from kiro_crew.apps import registry\n"
            "seen = {}\n"
            "for name in ('darwin', 'linux'):\n"
            "    sys.platform = name\n"
            "    seen[name] = importlib.reload(registry)._GIT_CLONE_LOCALE\n"
            "print(json.dumps(seen))\n"
        )
        source = Path(__file__).resolve().parents[1] / "src"
        env = {
            **os.environ,
            "KIROCREW_HOME": str(tmp_path / "data"),
            "PYTHONPATH": os.pathsep.join([str(source), os.environ.get("PYTHONPATH", "")]),
        }
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
            **UTF8_TEXT,
        )
        assert completed.returncode == 0, completed.stderr
        seen = json.loads(completed.stdout.strip().splitlines()[-1])
        assert seen == {"darwin": "en_US.UTF-8", "linux": "C.UTF-8"}

    def test_anonymous_git_env_pins_the_platform_valid_value(self):
        # End of the wire: the env the index-originated clone actually runs with
        # carries the platform-appropriate locale, not a macOS-invalid one.
        import sys

        from kiro_crew.apps import registry as reg

        env = reg.anonymous_git_env()
        expected = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
        assert env["LC_ALL"] == expected


class TestSslMarkerIsAnchoredNotBareSubstring:
    """classifier-marker-not-substring: the TLS/SSL failure-class marker MUST
    anchor on git/curl/(open|gnu)tls TLS-error phrasing, never the bare token
    ``ssl`` — that substring also appears in a repo URL (cloning
    ``github.com/openssl/openssl`` echoes the URL in stderr), and matching it
    would mislabel an ordinary auth/not-found failure ``a TLS/SSL error
    occurred`` — the exact false-positive class this table guards against."""

    _TLS_LABEL = "a TLS/SSL error occurred"

    def test_ssl_in_repo_url_is_not_labeled_a_tls_error(self):
        from kiro_crew.apps import registry as reg

        # A not-found failure whose stderr echoes a repo URL containing "ssl"
        # (openssl) is NOT a TLS error and must NOT get the TLS label. Fails at
        # 0e3001598 (bare "ssl" substring matches the URL); passes after.
        label = reg._redacted_git_failure_class(
            "fatal: repository 'https://github.com/openssl/openssl.git/' not found"
        )
        assert label != self._TLS_LABEL

    def test_gnutls_in_repo_url_is_not_labeled_a_tls_error(self):
        from kiro_crew.apps import registry as reg

        # A not-found failure whose stderr echoes a repo URL containing the
        # library name "gnutls" (github.com/gnutls/gnutls) is NOT a TLS error.
        # The marker anchors on git's full symbol "gnutls_handshake", never the
        # bare library name, so the URL cannot trip the TLS label.
        label = reg._redacted_git_failure_class(
            "fatal: repository 'https://github.com/gnutls/gnutls.git/' not found"
        )
        assert label != self._TLS_LABEL

    def test_genuine_tls_errors_still_labeled(self):
        from kiro_crew.apps import registry as reg

        # git/curl/(open|gnu)tls real TLS-error phrasings still map to the TLS
        # label so the classifier keeps recognizing genuine transport failures.
        for stderr in (
            "fatal: unable to access 'https://example.com/x.git/': "
            "SSL certificate problem: unable to get local issuer certificate",
            "fatal: unable to access 'https://example.com/x.git/': "
            "error:0A000086:SSL routines::certificate verify failed",
            "fatal: unable to access 'https://example.com/x.git/': "
            "Unsupported SSL backend 'schannel'",
            "fatal: unable to access 'https://example.com/x.git/': "
            "gnutls_handshake() failed: Error in the pull function.",
            "fatal: unable to access 'https://example.com/x.git/': TLS handshake failed",
        ):
            assert reg._redacted_git_failure_class(stderr) == self._TLS_LABEL

    def test_no_bare_ssl_token_marker_remains(self):
        from kiro_crew.apps import registry as reg

        # Every TLS-labeled marker is a multi-token phrase, never the bare token
        # "ssl" that would match a repo URL path segment.
        tls_markers = [
            marker for marker, label in reg._GIT_FAILURE_CLASS_LABELS if label == self._TLS_LABEL
        ]
        assert tls_markers, "expected at least one TLS marker"
        assert "ssl" not in tls_markers
        assert "gnutls" not in tls_markers
        for marker in tls_markers:
            # No TLS marker may appear as a substring of a repo URL that merely
            # names a TLS library (openssl, gnutls), or it would false-positive.
            assert marker not in "github.com/openssl/openssl.git"
            assert marker not in "github.com/gnutls/gnutls.git"


class TestRefErrorMarkerPrecision:
    """auth-marker-precision: the ref-error failure-class marker is anchored on
    git's own ref-error phrasing (``remote ref``), so an unrelated failure that
    merely contains ``does not exist`` is not mislabeled a missing ref."""

    def test_non_ref_does_not_exist_is_not_labeled_a_ref_error(self):
        from kiro_crew.apps import registry as reg

        # A pathspec/path error that contains "does not exist" but is NOT a git
        # ref error must NOT be classified as the requested-ref failure.
        label = reg._redacted_git_failure_class(
            "fatal: pathspec 'src/missing' does not exist in the working tree"
        )
        assert label != "the requested ref does not exist"

    def test_git_ref_error_still_classified(self):
        from kiro_crew.apps import registry as reg

        # git's actual missing-ref phrasing still maps to the ref label.
        assert (
            reg._redacted_git_failure_class("fatal: couldn't find remote ref refs/heads/nope")
            == "the requested ref does not exist"
        )
        assert (
            reg._redacted_git_failure_class("error: remote ref does not exist")
            == "the requested ref does not exist"
        )


class TestSiblingFailureShapesUseCodeNotError:
    """The three sibling shapes carry the human sentence in `error` and the slug in `code`.

    The install banner renders `result.error` verbatim and ignores `code`.
    """

    @pytest.mark.asyncio
    async def test_destination_not_a_checkout_slug_in_code(self, tmp_path):
        from kiro_crew.apps import registry as reg

        dest = tmp_path / "app-source"
        dest.mkdir()
        (dest / "not-a-repo.txt").write_text("plain files", encoding="utf-8")
        log: list[str] = []
        result = await reg._git_fetch_commit(
            "https://example.com/a.git",
            "0" * 40,
            dest,
            log,
            clone_env={},
            sandbox_mode="standard",
        )
        assert result is not None and result["ok"] is False
        assert result["code"] == "destination_not_a_checkout"
        # The banner-rendered `error` is a human sentence, not the slug.
        assert result["error"] != "destination_not_a_checkout"
        assert "not a git checkout" in result["error"]
        assert "message" not in result

    @pytest.mark.asyncio
    async def test_untrusted_clone_host_slug_in_code(self, tmp_path):
        from kiro_crew.apps import registry as reg

        dest = tmp_path / "clone-dest"
        with patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=False):
            result = await reg._git_clone_or_pull(
                "https://169.254.169.254/internal.git",
                "main",
                dest,
                [],
                index_originated=True,
            )
        assert result is not None and result["ok"] is False
        assert result["code"] == "untrusted_clone_host"
        assert result["error"] != "untrusted_clone_host"
        assert "untrusted host" in result["error"]
        assert "message" not in result

    @pytest.mark.asyncio
    async def test_existing_checkout_not_moved_aside_slug_in_code(self, tmp_path):
        from kiro_crew.apps import registry as reg

        dest = tmp_path / "source"
        (dest / ".git").mkdir(parents=True)

        async def _must_not_fetch(*a, **k):
            raise AssertionError("a refused move-aside must not reach the fetch")

        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch.object(reg, "_clone_origin_url", new=AsyncMock(return_value="https://x/y.git")),
            patch.object(reg, "_git_fetch_commit", new=_must_not_fetch),
            patch.object(reg, "_move_checkout_aside", new=AsyncMock(return_value=None)),
        ):
            result = await reg._git_clone_or_pull(
                "https://x/y.git", "main", dest, [], commit="0" * 40
            )
        assert result is not None and result["ok"] is False
        assert result["code"] == "existing_checkout_not_moved_aside"
        assert result["error"] != "existing_checkout_not_moved_aside"
        assert "could not be moved aside" in result["error"]
        assert "message" not in result

    @pytest.mark.asyncio
    async def test_originally_swapped_shapes_still_use_code(self, tmp_path):
        """Control: the two shapes swapped in the base PR are unchanged."""
        from kiro_crew.apps import registry as reg

        # unreadable_clone_origin: origin remote unreadable, refuse in place.
        dest = tmp_path / "unreadable"
        (dest / ".git").mkdir(parents=True)
        with (
            patch("kiro_crew.apps.registry.is_clone_host_trusted", return_value=True),
            patch.object(reg, "_clone_origin_url", new=AsyncMock(return_value=None)),
        ):
            result = await reg._git_clone_or_pull("https://x/y.git", "main", dest, [], commit="")
        assert result is not None and result["ok"] is False
        assert result["code"] == "unreadable_clone_origin"
        assert result["error"] != "unreadable_clone_origin"
        assert "message" not in result
