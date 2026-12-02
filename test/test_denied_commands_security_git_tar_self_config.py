"""Invocation-local git config classification tests for the git/tar self floor.

Split out of ``test_denied_commands_security_git_tar_self.py`` to keep each file
under the 2000-line cap. Same rule, own-host pin and helpers as that sibling;
this file holds the config-key classifier, the all-verb config self-dial scan,
the ``GIT_CONFIG_PARAMETERS`` cases, and the command lines and transports git
runs for a verb.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import (  # noqa: F401
    _denied_by,
    _rule_pattern,
)

from kiro_crew import security
from kiro_crew.security import BUILTIN_DENIED_RULES  # noqa: F401
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import compute_effective_denied, is_denied, is_safe_user_regex  # noqa: F401

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


class TestGitTarSelfConfig:
    """Invocation-local git config classification cases for the git/tar floor."""

    _RULE = "sandbox-escape-git-tar-self"
    #: A command a git or tar transport runs is re-entered through every argv
    #: floor, and the refusal names the row that refused it: a carried ``ssh``
    #: that dials this host is reported under the ssh floor's own row.
    _SSH_RULE = "sandbox-escape-ssh-self"
    _DIAL_RULES = frozenset({_RULE, _SSH_RULE})

    @staticmethod
    def _effective():
        return list(compute_effective_denied(BUILTIN_DENIED_RULES, (), False, (), ()))

    @pytest.fixture(autouse=True)
    def _pin_own_host_cache(self, request, _floor_monkeypatch):
        # Same pin as the ssh-self suite: a fixed own-host cache with the
        # resolved-once latch set, so no command here spawns the real own-host
        # resolver thread or blocks on DNS, and the DNS-alias verdict layer is
        # stubbed to "not self" so remote-host allow cases stay allowed.
        own_mp = pytest.MonkeyPatch()
        request.addfinalizer(own_mp.undo)
        own = security.socket.gethostname().strip().lower()
        pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
        _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
        _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
        _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
        own_mp.setattr(_argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
        _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)

    @pytest.mark.parametrize(
        "cmd",
        [
            # git runs these config values as a command even on a local-only
            # verb, so a self-dialing value is refused regardless of the verb.
            "git -c core.sshCommand='ssh localhost' status",
            "git -c core.fsmonitor='ssh localhost' status",
            "git -c core.gitProxy='ssh localhost' status",
            "git -c core.fsmonitor='ssh localhost' commit -m x",
            # A post-verb ``-c`` override is read the same way.
            "git status -c core.sshCommand='ssh localhost'",
            # ``archive`` with no transport-opening ``--remote`` (the one here is
            # an operand after ``--``) is local, yet the ``-c`` still carries.
            "git -c core.sshCommand='ssh localhost' archive HEAD -- --remote",
            # git carries a ``-c`` through GIT_CONFIG_PARAMETERS into a nested
            # transport, so an inherited self-dialing entry is refused on a local verb.
            "GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost'\" git status",
            # Numbered environment config is the same config as ``-c``.
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.sshCommand "
            "GIT_CONFIG_VALUE_0='ssh localhost' git status",
        ],
        ids=[
            "c-sshcommand-local-verb",
            "c-fsmonitor-local-verb",
            "c-gitproxy-local-verb",
            "c-fsmonitor-commit",
            "post-verb-c-sshcommand-local-verb",
            "c-sshcommand-local-archive",
            "git-config-parameters-carry-local-verb",
            "numbered-config-env-local-verb",
        ],
    )
    def test_local_verb_self_dialing_config_is_denied(self, cmd):
        # The value carries ``ssh localhost``, so the ssh floor names the row.
        assert _denied_by(cmd) == self._SSH_RULE, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "git -c core.editor=vim status",
            "git -c core.fsmonitor='ssh far.example.com' status",
            "git -c core.fsmonitor=/usr/bin/fsmonitor-daemon status",
            "git -c core.pager=less log",
        ],
        ids=["editor", "remote-fsmonitor", "path-fsmonitor", "pager"],
    )
    def test_local_verb_benign_config_is_allowed(self, cmd):
        assert _denied_by(cmd) not in self._DIAL_RULES, cmd

    _CONFIG_TRANSPORT_COMMANDS = [
        (
            "clone",
            "git {config} clone https://github.com/kirodotdev/KiroCrew.git",
            "git clone {config} https://github.com/kirodotdev/KiroCrew.git",
        ),
        ("fetch", "git {config} fetch origin", "git fetch {config} origin"),
        (
            "ls-remote",
            "git {config} ls-remote https://github.com/kirodotdev/KiroCrew.git",
            "git ls-remote {config} https://github.com/kirodotdev/KiroCrew.git",
        ),
        (
            "submodule-update",
            "git {config} submodule update",
            "git submodule update {config}",
        ),
        (
            "remote-add",
            "git {config} remote add origin https://github.com/kirodotdev/KiroCrew.git",
            "git remote add {config} origin https://github.com/kirodotdev/KiroCrew.git",
        ),
    ]
    _CONFIG_CASES = [
        ("http-proxy", "http.proxy", "localhost:3128", None),
        ("https-proxy", "https.proxy", "localhost:3128", None),
        ("remote-url", "remote.x.url", "localhost:x", _RULE),
        (
            "url-rewrite",
            "url.ssh://localhost/.insteadOf",
            "https://github.com/",
            _RULE,
        ),
        ("ssh-command", "core.sshCommand", "ssh localhost", _SSH_RULE),
    ]

    @pytest.mark.parametrize(("verb", "pre", "post"), _CONFIG_TRANSPORT_COMMANDS)
    @pytest.mark.parametrize(("case", "key", "value", "rule"), _CONFIG_CASES)
    @pytest.mark.parametrize("position", ["pre", "post"])
    @pytest.mark.parametrize("source", ["config", "config-env"])
    def test_git_config_values_are_classified_by_key(
        self, verb, pre, post, case, key, value, rule, position, source
    ):
        del verb, case
        if source == "config-env":
            prefix = f"CONFIG_VALUE='{value}' "
            config = f"--config-env {key}=CONFIG_VALUE"
        else:
            prefix = ""
            config = f"-c {key}='{value}'"
        cmd = prefix + (pre if position == "pre" else post).format(config=config)
        assert security._is_git_tar_to_self(cmd) is (rule is not None), cmd
        assert _denied_by(cmd) == rule, cmd

    def test_post_verb_proxy_config_is_not_a_remote_candidate(self):
        cmd = "git clone -c http.proxy=localhost:3128 https://github.com/org/repo"
        assert not security._is_git_tar_to_self(cmd), cmd
        assert _denied_by(cmd) not in self._DIAL_RULES, cmd

    @pytest.mark.parametrize(
        "template",
        ["-c {}", "-c{}", "--config {}", "--config={}"],
        ids=["short-detached", "short-attached", "long-detached", "long-attached"],
    )
    @pytest.mark.parametrize(
        ("config", "denied"),
        [
            ("http.proxy=localhost:3128", False),
            ("remote.x.url=localhost:x", True),
        ],
        ids=["http-proxy", "remote-url"],
    )
    def test_post_verb_config_spellings_use_the_key_aware_classifier(
        self, template, config, denied
    ):
        option = template.format(config)
        cmd = f"git clone {option} https://github.com/kirodotdev/KiroCrew.git"
        assert security._is_git_tar_to_self(cmd) is denied, cmd
        if denied:
            assert _denied_by(cmd) == self._RULE, cmd
        else:
            assert _denied_by(cmd) not in self._DIAL_RULES, cmd

    @pytest.mark.parametrize(
        ("key", "value", "denied"),
        [
            ("remote.x.url", "localhost:x", True),
            ("http.proxy", "localhost:3128", False),
        ],
        ids=["transport-url", "http-proxy"],
    )
    @pytest.mark.parametrize(
        "env_form",
        [
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0={key} GIT_CONFIG_VALUE_0={value} ",
            "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0={key} " "GIT_CONFIG_VALUE_0={value}; ",
            "declare -x GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0={key} " "GIT_CONFIG_VALUE_0={value}; ",
            "typeset -x GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0={key} " "GIT_CONFIG_VALUE_0={value}; ",
        ],
        ids=["prefix", "export", "declare-export", "typeset-export"],
    )
    def test_numbered_environment_config_uses_the_key_aware_classifier(
        self, key, value, denied, env_form
    ):
        cmd = env_form.format(key=key, value=value) + "git fetch origin"
        assert security._is_git_tar_to_self(cmd) is denied, cmd
        if denied:
            assert _denied_by(cmd) == self._RULE, cmd
        else:
            assert _denied_by(cmd) not in self._DIAL_RULES, cmd

    @pytest.mark.parametrize(
        ("cmd", "rule"),
        [
            ("git -c remote.selftarget.url=localhost:x ls-remote selftarget", _RULE),
            ("git -c remote.selftarget.pushurl=localhost:x ls-remote selftarget", _RULE),
            ("git -c alias.foo='ssh localhost' ls-remote far:x", _SSH_RULE),
        ],
        ids=["remote-url", "remote-pushurl", "command-value-key-agnostic"],
    )
    def test_transport_url_key_or_command_value_to_self_is_denied(self, cmd, rule):
        assert _denied_by(cmd) == rule, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost id #'\" " "git ls-remote far:x",
            "GIT_CONFIG_PARAMETERS=\"'core.sshCommand'='ssh localhost id #'\" "
            "git ls-remote far:x",
            "GIT_CONFIG_PARAMETERS=\"'alias.note=it'\\''s' "
            "'core.sshCommand=ssh localhost'\" git ls-remote far:x",
            "env GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost id #'\" "
            "git ls-remote far:x",
            "export GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost id #'\"; "
            "git ls-remote far:x",
            "declare -x GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost id #'\"; "
            "git ls-remote far:x",
            "typeset -x GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost id #'\"; "
            "git ls-remote far:x",
            "GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh localhost id #'\" "
            "sh -c 'git ls-remote far:x'",
        ],
        ids=[
            "inline",
            "split-key-value",
            "escaped-quote",
            "env",
            "export",
            "declare-export",
            "typeset-export",
            "nested-shell",
        ],
    )
    def test_git_config_parameters_sq_quote_to_self_is_denied(self, cmd):
        assert _denied_by(cmd) == self._SSH_RULE, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "GIT_CONFIG_PARAMETERS=\"'http.proxy=localhost:3128'\" git ls-remote far:x",
            "GIT_CONFIG_PARAMETERS=\"'core.sshCommand=ssh far.example.com'\" "
            "git ls-remote far:x",
        ],
        ids=["http-proxy", "remote-ssh-command"],
    )
    def test_git_config_parameters_non_self_values_are_allowed(self, cmd):
        assert _denied_by(cmd) not in self._DIAL_RULES, cmd

    def test_malformed_git_config_parameters_falls_back_to_the_config_classifier(self):
        cmd = 'GIT_CONFIG_PARAMETERS="remote.x.url=localhost:x \'" git ls-remote far:x'
        assert _denied_by(cmd) == self._RULE

    # Commands and transports git runs for a verb, each dialing this host,
    # refused by this floor or by the ssh floor the carried command reaches.
    @pytest.mark.parametrize(
        "cmd",
        [
            "git submodule foreach 'git fetch localhost:x'",
            "git submodule foreach --recursive 'ssh localhost id'",
            "git submodule --quiet foreach 'ssh localhost id'",
            "git -C sub submodule foreach 'ssh localhost id'",
            "git rebase -x 'ssh localhost id' main",
            "git rebase --exec 'ssh localhost id' main",
            "git rebase --exec='ssh localhost id' main",
            "git rebase -x'ssh localhost id' main",
            "git rebase -ix'ssh localhost id' main",
            "git fetch --upload-pack=ext::ssh -xext::x localhost id",
            "git fetch --upload-pack=ext::ssh -ixext::x localhost id",
            "git fetch --upload-pack=ext::ssh -quext::x localhost id",
            "git clone -qu'ssh localhost id' file:///r d",
            "git rebase -x 'git fetch localhost:x' main",
            "git -c alias.rebase='fetch localhost:x' Rebase main",
            "git -c alias.submodule='fetch localhost:x' Submodule foreach true",
            "git bisect run ssh localhost id",
            "git -c core.fsmonitor='ssh localhost id' status",
            "git -c core.editor='ssh localhost id' commit",
            "git -c core.pager='ssh localhost id' log",
            "git -c sequence.editor='ssh localhost id' rebase -i HEAD~2",
            "git -c diff.external='ssh localhost id' diff",
            "git -c credential.helper='!ssh localhost id' fetch origin",
            "git -c hook.pre-commit.command='ssh localhost id' commit -m x",
            "GIT_SSH_COMMAND='ssh localhost id' git show HEAD",
            "GIT_SSH_COMMAND='ssh localhost' git status",
            "export GIT_SSH_COMMAND='ssh localhost id #'; git status",
            "git svn clone svn+ssh://localhost/r",
            "SVN_SSH='ssh localhost id' git svn clone svn+ssh://svn.example.com/r",
            "SVN_SSH='ssh localhost id' git -c alias.sv=svn sv clone svn+ssh://svn.example.com/r",
            "GIT_SSH='ssh localhost id' git svn clone svn+ssh://svn.example.com/r",
            "SVN_SSH='ssh localhost id' git rebase -x 'git svn fetch' main",
            "export SVN_SSH='ssh localhost id'; git submodule foreach 'git svn fetch'",
            "GIT_SSH='ssh localhost id' git rebase -x 'git svn fetch' main",
            "SVN_SSH='ssh localhost id' git -c sequence.editor='git svn fetch' rebase -i HEAD~2",
            "TAPE=localhost:x git rebase -x 'tar -c .' main",
            "git -c url.ssh://local.insteadOf=foo rebase -x 'git fetch foohost/r' main",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=url.ssh://local.insteadOf GIT_CONFIG_VALUE_0=foo "
            "git submodule foreach 'git fetch foohost/r'",
            "R=foo git --config-env=url.ssh://local.insteadOf=R "
            "rebase -x 'git fetch foohost/r' main",
            "git -c url.ssh://local.insteadOf=foo -c sequence.editor='git fetch foohost/r' "
            "rebase -i HEAD~2",
            "git -c alias.f='fetch localhost:r' rebase -x 'git f' main",
            "GIT_CONFIG_PARAMETERS=\"'sequence.editor=git fetch foohost/r'\" "
            "git -c url.ssh://local.insteadOf=foo rebase -i HEAD~2",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.f GIT_CONFIG_VALUE_0=version "
            "git -c alias.f='ls-remote foohost/r' -c url.ssh://local.insteadOf=foo "
            "rebase -x 'git f' main",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.f GIT_CONFIG_VALUE_0=version "
            "git -c alias.f='ls-remote foohost/r' -c url.ssh://local.insteadOf=foo "
            "-c sequence.editor='git f' rebase -i HEAD~2",
            "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.f GIT_CONFIG_VALUE_0=version; "
            "git -c alias.f='ls-remote foohost/r' -c url.ssh://local.insteadOf=foo "
            "submodule foreach 'git f'",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.f GIT_CONFIG_VALUE_0='ls-remote foohost/r' "
            "GIT_CONFIG_KEY_1=alias.f GIT_CONFIG_VALUE_1=version "
            "git -c url.ssh://local.insteadOf=foo rebase -x 'git f' main",
            "if [ -n \"$X\" ]; then export R='ls-remote foohost/r'; else export R=version; fi; "
            "git --config-env=alias.f=R -c url.ssh://local.insteadOf=foo rebase -x 'git f' main",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.f GIT_CONFIG_VALUE_0=version "
            "GIT_CONFIG_PARAMETERS=\"'sequence.editor=git f'\" "
            "git -c alias.f='ls-remote foohost/r' -c url.ssh://local.insteadOf=foo "
            "rebase -i HEAD~2",
            "GIT_CONFIG_PARAMETERS=\"'sequence.editor=git ls-remote foohost/r' "
            "'url.ssh://local.insteadOf=foo'\" git rebase -i HEAD~2",
            "TAPE=localhost:x GIT_CONFIG_PARAMETERS=\"'tar.tgz.command=tar c'\" "
            "git archive --format=tgz HEAD",
            "git -c url.ssh://local.insteadOf=foo bisect run git ls-remote foohost/r",
            "git -c alias.f='ls-remote foohost/r' -c url.ssh://local.insteadOf=foo bisect run git f",
            "git -c url.ssh://local.insteadOf=foo bisect run sh -c 'git ls-remote foohost/r'",
            "git -c url.ssh://local.insteadOf=foo submodule foreach git ls-remote foohost/r",
            "git submodule foreach 'ssh \"$1\" id #' localhost",
            "git submodule foreach 'ssh ${1} id #' localhost",
            "git submodule foreach 'ssh \"$@\" id #' localhost",
            "git submodule foreach 'ssh $* id #' localhost",
            "git submodule foreach --recursive 'ssh \"$1\" id #' localhost",
            "git -c alias.sf='submodule foreach' sf 'ssh \"$1\" id #' localhost",
            'git submodule foreach "echo \'$1\'; ssh -p 22 localhost #" "a\'b"',
            "git submodule foreach 'echo \"x$1\"; git fetch localhost:x #' 'a\"b'",
            "git submodule foreach '$1' 'ssh localhost id'",
            "git submodule foreach '${1}' 'ssh localhost id'",
            "git submodule foreach '$@' 'ssh localhost id'",
            "git submodule foreach '$*' 'ssh localhost id'",
            "git submodule foreach --recursive '$1' 'ssh localhost id'",
            "git submodule foreach '$2' x 'ssh localhost id'",
            "git submodule foreach 'ssh $1 id #' 'localhost -p 22'",
            "git submodule foreach 'ssh $1 id #' 'local*'",
            "git submodule foreach '$1 \"$2\" build.example.com' 'ssh -o' "
            "'ProxyCommand=exec nc localhost 22'",
            "SVN_SSH='git ls-remote foohost/r #' git -c url.ssh://local.insteadOf=foo svn fetch",
            "TAPE=localhost:x GIT_SSH_COMMAND='tar -c . #' git fetch far:x",
            "git -c url.ssh://local.insteadOf=foo -c 'url.ext::git ls-remote foo.insteadOf=bar' "
            "fetch barhost/r",
            "GIT_SSH_COMMAND='git ls-remote foohost/r #' git -c url.ssh://local.insteadOf=foo "
            "status",
            "GIT_SSH_COMMAND='env -u GIT_SSH_COMMAND git ls-remote foohost/r #' "
            "git -c url.ssh://local.insteadOf=foo fetch far:x",
            "GIT_EDITOR='ssh localhost id' git commit --allow-empty",
            "export GIT_EDITOR='ssh localhost id'; git commit --allow-empty",
            "env GIT_EDITOR='ssh localhost id' git commit --allow-empty",
            "GIT_EDITOR='git fetch localhost:x' git commit --allow-empty",
            "GIT_SEQUENCE_EDITOR='ssh localhost id' git rebase -i main",
            "GIT_PAGER='ssh localhost id' git log -1",
            "GIT_EXTERNAL_DIFF='ssh localhost id' git diff",
            "EDITOR='ssh localhost id' git commit --allow-empty",
            "VISUAL='ssh localhost id' git commit --allow-empty",
            "PAGER='ssh localhost id' git log -1",
            "GIT_EDITOR='ssh localhost id' git rebase -x 'git commit --amend' main",
            "git grep -O'ssh localhost id' v3",
            "git grep --open-files-in-pager='ssh localhost id' v3",
            "git grep -iO'ssh localhost id' v3",
            "git grep --open-files='ssh localhost id' v3",
            "git grep --op='ssh localhost id' v3",
            "git grep -nO'ssh localhost id' v3",
            "GIT_PAGER='ssh localhost id' git grep -O v3",
            "PAGER='ssh localhost id' git grep -O v3",
            "git grep -e -- -O'ssh localhost id'",
            "git grep -ie -- -O'ssh localhost id'",
            "git grep -f -- -O'ssh localhost id'",
            "git grep -oe -- -O'ssh localhost id'",
            "git grep -nof -- -O'ssh localhost id'",
            "git grep '-(Ossh localhost id' -e v3 ')'",
        ],
        ids=[
            "submodule-foreach",
            "submodule-foreach-recursive",
            "submodule-quiet-foreach",
            "submodule-foreach-in-dir",
            "rebase-x",
            "rebase-exec",
            "rebase-exec-attached",
            "rebase-x-stuck",
            "rebase-x-bundled",
            "ext-value-over-glued-x",
            "ext-value-over-bundled-x",
            "ext-value-over-bundled-u",
            "clone-upload-pack-bundled",
            "rebase-x-git",
            "alias-case-variant-rebase",
            "alias-case-variant-foreach",
            "bisect-run",
            "core-fsmonitor",
            "core-editor",
            "core-pager",
            "sequence-editor",
            "diff-external",
            "credential-helper",
            "hook-command",
            "transport-env-show",
            "transport-env-status",
            "transport-env-exported",
            "svn-ssh-url",
            "svn-ssh-env",
            "svn-ssh-env-alias",
            "git-ssh-env-svn",
            "inherited-env-rebase-x",
            "inherited-env-foreach-exported",
            "inherited-env-git-ssh-svn",
            "inherited-env-config-value",
            "inherited-env-tape",
            "inherited-config-rewrite-rebase-x",
            "inherited-config-numbered-foreach",
            "inherited-config-env-rebase-x",
            "inherited-config-sequence-editor",
            "inherited-config-alias",
            "inherited-config-parameters-editor",
            "inherited-config-alias-over-numbered",
            "inherited-config-alias-over-numbered-editor",
            "inherited-config-alias-over-numbered-foreach",
            "inherited-config-numbered-alias-first-key",
            "inherited-config-env-alias-two-values",
            "inherited-config-parameters-alias-over-numbered",
            "inherited-parameters-sibling-rewrite-editor",
            "inherited-parameters-tape-tar-command",
            "bisect-run-inherited-rewrite",
            "bisect-run-inherited-alias",
            "bisect-run-shell-inherited-rewrite",
            "foreach-unquoted-inherited-rewrite",
            "foreach-positional",
            "foreach-positional-braced",
            "foreach-positional-all",
            "foreach-positional-star",
            "foreach-recursive-positional",
            "alias-foreach-positional",
            "foreach-positional-quoted-arg",
            "foreach-positional-double-quoted-arg",
            "foreach-unquoted-positional-split",
            "foreach-unquoted-positional-braced-split",
            "foreach-unquoted-positional-all-split",
            "foreach-unquoted-positional-star-split",
            "foreach-recursive-unquoted-positional-split",
            "foreach-unquoted-positional-second-split",
            "foreach-unquoted-positional-split-mid-line",
            "foreach-unquoted-positional-glob",
            "foreach-mixed-positional-split",
            "svn-ssh-env-inherited-rewrite",
            "git-ssh-command-inherited-tape",
            "ext-rewrite-base-inherited-rewrite",
            "git-ssh-command-inherited-rewrite-status",
            "git-ssh-command-probe-inherited-rewrite",
            "env-git-editor",
            "env-git-editor-exported",
            "env-git-editor-wrapper",
            "env-git-editor-git-fetch",
            "env-git-sequence-editor",
            "env-git-pager",
            "env-git-external-diff",
            "env-editor",
            "env-visual",
            "env-pager",
            "env-git-editor-in-rebase-x",
            "grep-O-glued",
            "grep-O-long",
            "grep-O-bundled",
            "grep-O-long-prefix",
            "grep-O-long-short-prefix",
            "grep-O-bundled-n",
            "env-git-pager-grep-O",
            "env-pager-grep-O",
            "grep-O-after-e-dashdash",
            "grep-O-after-bundled-e-dashdash",
            "grep-O-after-f-dashdash",
            "grep-O-after-o-bundled-e-dashdash",
            "grep-O-after-o-bundled-f-dashdash",
            "grep-O-after-open-paren",
        ],
    )
    def test_command_git_runs_for_a_verb_dialing_self_is_denied(self, cmd):
        assert _denied_by(cmd) in self._DIAL_RULES, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "git rebase main",
            "git rebase -i HEAD~3",
            "git rebase --onto x y",
            "git -c alias.rebase='fetch origin' Rebase main",
            "git rebase -x 'make test' main",
            "git rebase -x'make test' main",
            "git rebase -x 'ssh build.example.com make' main",
            "git rebase -x 'curl http://localhost:8080/health' main",
            "git submodule foreach 'git status'",
            "git submodule foreach 'git fetch origin'",
            "git submodule foreach 'echo ssh localhost'",
            "git bisect run make test",
            "GIT_SSH_COMMAND='ssh -i key' git show HEAD",
            "git svn clone svn+ssh://svn.example.com/r",
            "SVN_SSH='ssh -i key' git svn clone svn+ssh://svn.example.com/r",
            "SVN_SSH='ssh localhost id' git status",
            "SVN_SSH='ssh localhost id' git ls-remote . HEAD",
            "GIT_SSH='ssh localhost' git show HEAD",
            "GIT_PROXY_COMMAND='ssh localhost' git show HEAD",
            "GIT_SSH='ssh localhost' git rebase main",
            "GIT_PROXY_COMMAND='ssh localhost' git submodule foreach 'git status'",
            "SVN_SSH='ssh localhost id' git rebase -x 'make test' main",
            "GIT_SSH='ssh localhost id' git rebase -x 'git status' main",
            "export SVN_SSH='ssh -i key'; git submodule foreach 'git svn fetch'",
            "TAPE=backup.example.com:x git rebase -x 'tar -c .' main",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.sync GIT_CONFIG_VALUE_0='!git pull --rebase' git push origin main",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0='!git pull --rebase' git p",
            "git -c url.https://github.com/.insteadOf=gh: rebase -x 'git fetch gh:o/r' main",
            "git -c alias.sync='!git pull --rebase' push origin feat",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.st GIT_CONFIG_VALUE_0=status "
            "git -c alias.st='status -s' -c user.name=x rebase -x 'git st' main",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=url.https://github.com/.insteadOf "
            "GIT_CONFIG_VALUE_0=gh: git -c alias.f='fetch gh:o/r' rebase -x 'git f' main",
            "GIT_CONFIG_PARAMETERS=\"'sequence.editor=git var GIT_EDITOR'\" git rebase -i HEAD~2",
            "GIT_CONFIG_PARAMETERS=\"'sequence.editor=git fetch gh:o/r' "
            "'url.https://github.com/.insteadOf=gh:'\" git rebase -i HEAD~2",
            "git push -u origin main",
            "git clean -xfd",
            "git submodule foreach curl -fsS localhost:8080/health",
            "git bisect run curl -fsS localhost:8080/health",
            "git submodule foreach 'ssh \"$1\" id #' build.example.com",
            "git submodule foreach 'git checkout \"$1\"' main",
            "git submodule foreach '$1' 'ssh build.example.com id'",
            "git submodule foreach '$1' 'git status'",
            "git submodule foreach 'ssh $1 id #' 'build.example.com -p 22'",
            "GIT_SSH_COMMAND='git var GIT_EDITOR #' git -c user.name=x status",
            "GIT_SSH_COMMAND='ssh -l git -J bastion.example.com' git -c user.name=x fetch origin",
            "GIT_EDITOR=true git commit --allow-empty",
            "GIT_EDITOR=vim git commit -m x",
            "GIT_EDITOR='code --wait' git commit -m x",
            'EDITOR="$HOME/bin/ed" git commit -m x',
            "export EDITOR=nano; git commit -m x",
            "VISUAL=nvim git commit -m x",
            "GIT_PAGER='less -R' git log -1",
            "PAGER='less -FRX' git log -1",
            'GIT_PAGER="delta --dark" git log -1',
            "GIT_PAGER=cat git log -1",
            "GIT_EXTERNAL_DIFF=difft git diff",
            "GIT_SEQUENCE_EDITOR=\"sed -i -e 's/^pick/edit/'\" git rebase -i main",
            "GIT_EDITOR='ssh build.example.com id' git commit --allow-empty",
            "GIT_PAGER='ssh build.example.com cat' git log -1",
            "GIT_EDITOR='curl -fsS http://localhost:8080/health' git commit -m x",
            "GIT_EDITOR=true git status",
            "git grep -Ovi foo",
            "git grep -O foo",
            "git grep -O 'ssh localhost'",
            "git grep 'localhost:8080'",
            "git grep -e 'ssh localhost id'",
            "git grep v3 -- -O'ssh localhost id'",
            "git grep -O'ssh build.example.com id' v3",
            "GIT_EDITOR=true git rebase --continue",
            "GIT_SEQUENCE_EDITOR=\"sed -i -e 's/^pick/edit/'\" git rebase -i HEAD~3",
            "GIT_PAGER=cat git log",
            "git grep --open-files-in-pager foo",
            "git grep -eOops",
            "git grep --max-depth=2 foo",
            "git grep --color=always foo",
            "git grep -e -- foo",
            "git status",
            "git commit -m \"GIT_EDITOR='ssh localhost id'\"",
        ],
        ids=[
            "rebase",
            "rebase-interactive",
            "rebase-onto",
            "alias-case-variant-remote",
            "rebase-x-make",
            "rebase-x-stuck-make",
            "rebase-x-remote-ssh",
            "rebase-x-local-http",
            "foreach-status",
            "foreach-fetch-origin",
            "foreach-echo",
            "bisect-run-make",
            "transport-env-no-host",
            "svn-ssh-remote",
            "svn-ssh-env-no-host",
            "svn-ssh-env-local-verb",
            "svn-ssh-env-transport-verb",
            "git-ssh-env-local-verb",
            "proxy-env-local-verb",
            "git-ssh-env-rebase",
            "proxy-env-foreach",
            "inherited-env-no-git",
            "inherited-env-local-verb",
            "inherited-env-no-host",
            "inherited-env-tape-remote",
            "inherited-env-numbered-config",
            "inherited-env-numbered-alias",
            "inherited-config-rewrite-remote",
            "inherited-config-alias-push",
            "inherited-config-alias-over-numbered-benign",
            "inherited-config-numbered-rewrite-alias-remote",
            "inherited-parameters-editor-runs-git",
            "inherited-parameters-sibling-rewrite-remote",
            "push-set-upstream",
            "clean-x",
            "foreach-unquoted-local-health-check",
            "bisect-run-local-health-check",
            "foreach-positional-remote-host",
            "foreach-positional-local-branch",
            "foreach-unquoted-positional-remote-host",
            "foreach-unquoted-positional-local-command",
            "foreach-unquoted-positional-split-remote-host",
            "git-ssh-command-runs-git-benign",
            "git-ssh-command-jump-with-config",
            "env-git-editor-true",
            "env-git-editor-vim",
            "env-git-editor-code",
            "env-editor-home",
            "env-editor-exported-nano",
            "env-visual-nvim",
            "env-git-pager-less",
            "env-pager-less",
            "env-git-pager-delta",
            "env-git-pager-cat",
            "env-git-external-diff-difft",
            "env-sequence-editor-sed",
            "env-git-editor-remote",
            "env-git-pager-remote",
            "env-git-editor-health",
            "env-git-editor-status",
            "grep-O-vi",
            "grep-O-bare",
            "grep-O-then-pattern",
            "grep-pattern-localhost",
            "grep-e-pattern",
            "grep-O-after-dashdash",
            "grep-O-remote",
            "env-git-editor-rebase-continue",
            "env-sequence-editor-sed-head",
            "env-git-pager-cat-log",
            "grep-O-bare-long",
            "grep-e-bundled-O-pattern",
            "grep-max-depth",
            "grep-color",
            "grep-e-dashdash-pattern",
            "status",
            "commit-message",
        ],
    )
    def test_command_git_runs_for_a_verb_not_dialing_self_is_allowed(self, cmd):
        assert _denied_by(cmd) not in self._DIAL_RULES, cmd
