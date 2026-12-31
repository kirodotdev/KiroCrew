"""A name-based auto-approve must not be honoured for a shadowed program name.

Trust grants and the read-only allowlist authorize a
command by program NAME, while the shell resolves that name afterwards through a
``PATH`` that can lead with directories the agent itself writes. These tests pin
both halves -- the decision function and the tiers wired to it.

Every test that resolves a name builds its own ``PATH`` and its own stand-in for
the trusted system directories, so no assertion depends on what the host has
installed.
"""

from __future__ import annotations

import asyncio
import os
import shlex

import pytest
from denied_builtins_on import manager_with_builtins_on
from test_gate_tiers import gate_world  # noqa: F401

import kiro_crew.env_own_kirocrew_posix as own_mod
from kiro_crew import name_grant, platform_compat
from kiro_crew.env_own_kirocrew_posix import posix_forwarder
from kiro_crew.hooks import TOOL_AUTO_APPROVE, HookManager, HooksConfig
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="resolution fixtures rely on the POSIX execute bit and a ':'-joined PATH",
)


def _program(directory, name: str) -> str:
    """Create an executable *name* in *directory* and return its path.

    Written as a BINARY (no shebang), because that is what the programs this
    module vouches for actually are -- ``/usr/bin/head`` is ELF, not a script.
    A test that needs an interpreter chain writes its own shebang file, so the
    chain is exercised where it is the subject rather than everywhere by
    accident.
    """

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"\x7fELF\x02\x01\x01\x00 not a real binary\n")
    path.chmod(0o700)
    return str(path)


@pytest.fixture(autouse=True)
def _clear_pins():
    """Each test starts with no pinned identities.

    The pin store is process-wide by design (a file's identity is not a property
    of one session), so tests must not inherit each other's observations.
    """

    name_grant._PINS.clear()
    yield
    name_grant._PINS.clear()


@pytest.fixture
def world(interpreter_root, monkeypatch):
    """A hermetic search path plus a stand-in for the system bin directories.

    Returns the tuple ``(system_dir, user_dir)``: ``user_dir`` comes FIRST on the
    search path, which is the ordering the issue reports on a real host. Both sit
    under ``interpreter_root`` because the interpreter-chain tests name their
    programs on ``#!`` lines.
    """

    system_dir = interpreter_root / "usr" / "bin"
    user_dir = interpreter_root / "home" / ".local" / "bin"
    system_dir.mkdir(parents=True)
    user_dir.mkdir(parents=True)

    monkeypatch.setattr(
        name_grant,
        "_agent_search_path",
        lambda: os.pathsep.join([str(user_dir), str(system_dir)]),
    )

    def fake_system_bin(name: str) -> str | None:
        candidate = system_dir / name
        return str(candidate) if candidate.is_file() else None

    monkeypatch.setattr(platform_compat, "trusted_system_bin", fake_system_bin)
    # No project checkout / workspace root unless a test declares one.
    monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())
    # The fixture's search path is absolute by construction; pin the ambiguity
    # answer so no assertion here depends on the host's own PATH (a runner with
    # an empty entry would otherwise refuse every command for the right reason
    # and fail every test for the wrong one).
    monkeypatch.setattr(name_grant, "_path_is_ambiguous", lambda: False)
    return system_dir, user_dir


class TestProgramNames:
    """Every command position is collected, and only command positions."""

    def test_pipeline_and_chain_positions(self):
        assert name_grant.program_names("cat a | grep x | wc -l") == ["cat", "grep", "wc"]
        assert name_grant.program_names("cd /tmp && ls") == ["cd", "ls"]
        assert name_grant.program_names("a; b || c") == ["a", "b", "c"]

    def test_environment_prefix_keeps_the_position_open(self):
        assert name_grant.program_names("FOO=bar head x") == ["head"]
        assert name_grant.program_names("A=1 B=2 grep x") == ["grep"]

    @pytest.mark.parametrize(
        "assignment",
        ["PATH=/writable/bin", "LD_PRELOAD=/tmp/eve.so", "BASH_ENV=/tmp/rc", "IFS=x"],
    )
    def test_execution_affecting_assignment_refuses(self, assignment):
        # `PATH=/writable/bin head file` decides which `head`
        # runs, and the loader variables decide what code runs inside it. A
        # leading assignment must not be skipped to vouch for the system `head`.
        assert name_grant.program_names(f"{assignment} head file") is None

    @pytest.mark.parametrize(
        "command",
        [
            # A TOOL pointed at a helper command by its environment.
            "GIT_SSH_COMMAND=/writable/evil git fetch ssh://x",
            "GIT_EXTERNAL_DIFF=/writable/evil git diff",
            # An INTERPRETER told to load extra code first.
            "PYTHONPATH=/writable python3 x",
            "NODE_OPTIONS=--require=/writable/evil node x",
            "PERL5OPT=-Mevil perl x",
            "RUBYOPT=-revil ruby x",
            "JAVA_TOOL_OPTIONS=-javaagent:/writable/e.jar java X",
            # The FAMILIES, not just the spellings above: a name this list never
            # enumerates is still refused when it is shaped like one of them.
            "SOMETOOL_OPTIONS=--load=/writable/evil head file",
            "WHATEVERLIB=/writable head file",
            "LD_SOMETHING_NEW=/writable head file",
        ],
    )
    def test_code_injecting_assignment_refuses(self, command):
        # The base program really is the trusted system one,
        # so resolving its name answers nothing: `GIT_SSH_COMMAND=/writable/evil
        # git fetch` vouched for `/usr/bin/git` and ran the planted file. Same
        # shape as `LD_PRELOAD`, arriving through a tool's or interpreter's own
        # configuration. Matched as FAMILIES because each round found one more
        # interpreter with its own spelling, so an exact list is only ever as
        # complete as the last person to think about it.
        assert name_grant.program_names(command) is None

    @pytest.mark.parametrize(
        "command",
        ["FOO=bar head x", "A=1 B=2 head x", "MY_TOKEN=abc head x"],
    )
    def test_an_ordinary_assignment_is_still_skipped(self, command):
        # The other side of the rule: an assignment that changes a program's
        # INPUTS is not a statement about what runs, so it must not cost a prompt.
        assert name_grant.program_names(command) == ["head"]

    @pytest.mark.parametrize(
        "token",
        ["PATH+=:.", "PATH+=:/writable", "A[0]=x", "=bare"],
    )
    def test_non_plain_assignment_token_refuses(self, token):
        # Only a strict `NAME=value` prefix is a benign
        # assignment. A compound (`PATH+=:.`) or an array element is a state
        # change this walk cannot evaluate, and skipping it left the program after
        # it unchecked.
        assert name_grant.program_names(f"{token} payload") is None

    def test_a_benign_assignment_prefix_still_walks(self):
        assert name_grant.program_names("FOO=bar head x") == ["head"]

    def test_redirect_target_is_not_a_program(self):
        # `>` is punctuation but does NOT open a command position: what follows
        # is a file. Judging it would resolve an operand.
        assert name_grant.program_names("head x > /tmp/out") == ["head"]
        assert name_grant.program_names("head x 2>&1") == ["head"]

    def test_leading_redirect_does_not_hide_the_program(self):
        # A redirect may PRECEDE the program, and the
        # fd prefix arrives as its own token, so a position-closing rule would make
        # the real program invisible.
        assert name_grant.program_names("2>/dev/null head README.md") == ["head"]
        assert name_grant.program_names("2>&1 head x") == ["head"]
        assert name_grant.program_names(">out head x") == ["head"]
        assert name_grant.program_names("cat a | 2>/dev/null grep x") == ["cat", "grep"]

    def test_substitution_inner_program_is_collected(self):
        assert name_grant.program_names("echo $(head x)") == ["echo", "head"]

    def test_quoted_separator_is_not_a_position(self):
        assert name_grant.program_names("echo 'a && b'") == ["echo"]

    def test_untokenizable_is_none_not_empty(self):
        # None means "argv could not be established", which the caller refuses.
        # An empty list would read as "no programs found" and be honoured.
        assert name_grant.program_names("head 'unbalanced") is None

    @pytest.mark.parametrize(
        "command",
        [
            "head x | { evil; }",  # `{` read as the program
            "if true; then evil; fi",
            "for f in a b; do evil; done",
            "while true; do evil; done",
            "! evil",
            "time evil",
            "case x in a) evil;; esac",
        ],
    )
    def test_unmodelled_grammar_is_none(self, command):
        # This walk models simple commands joined by pipes, `&&`/`||`/`;` and
        # subshells. A reserved word means the real program hides behind a syntax
        # word, so the answer is "unknown", never the subset it could see.
        assert name_grant.program_names(command) is None

    def test_newline_is_a_command_separator(self):
        # shlex treats a newline as ordinary whitespace, so
        # `head file\npayload` hands back ['head', 'file', 'payload'] and the
        # second command sits in operand position, invisible.
        assert name_grant.program_names("head file\npayload") == ["head", "payload"]
        assert name_grant.program_names("head a\r\ngrep b\rwc c") == ["head", "grep", "wc"]

    def test_newline_inside_quotes_refuses(self):
        # Splitting a quoted newline leaves that line unbalanced, which is the
        # safe direction: refuse rather than mis-read.
        assert name_grant.program_names("grep 'a\nb' file") is None

    @pytest.mark.parametrize(
        "command",
        [
            "head x;(payload)",  # `;(` arrives as ONE token
            "head x&&(payload)",
            "head x|(payload)",
            "head x;>out payload",
        ],
    )
    def test_composite_operator_is_refused(self, command):
        # `shlex` groups a run of punctuation into one token, so these matched no
        # operator and were skipped -- losing the command they introduce.
        assert name_grant.program_names(command) is None

    def test_spaced_forms_of_those_still_walk(self):
        assert name_grant.program_names("head x; (payload)") == ["head", "payload"]
        assert name_grant.program_names("head x && (payload)") == ["head", "payload"]

    def test_subshell_is_still_walked(self):
        # `(` opens a command position, so a subshell needs no refusal.
        assert name_grant.program_names("head x && (grep y)") == ["head", "grep"]


class TestLoopSafety:
    """The check does filesystem work, so it must only ever run off the loop."""

    def test_the_downgrade_helper_runs_it_in_a_thread(self):
        # Every rung on every surface reaches this check through ONE off-loop
        # entry point, and that entry point is what hands it to a worker
        # thread. Pinning both facts here is what keeps a future edit from
        # calling it straight from the loop.
        import inspect

        entry = name_grant.refusal_for_command_off_loop
        assert inspect.iscoroutinefunction(entry)
        # Whitespace-folded: the call wraps once it carries the shell keyword.
        assert "asyncio.to_thread(name_grant_refusal," in "".join(inspect.getsource(entry).split())
        # And it is the only thread dispatch in the module and its owners.
        from kiro_crew import name_grant_lookup, name_grant_refusals, name_grant_tables

        family = (name_grant, name_grant_refusals, name_grant_tables, name_grant_lookup)
        source = "".join("".join(inspect.getsource(module).split()) for module in family)
        assert source.count("asyncio.to_thread(name_grant_refusal") == 1

    @pytest.mark.usefixtures("gate_world")
    def test_the_loop_bound_gate_never_resolves_a_name(self):
        # `HookManager.judge` is synchronous and called on the loop, so it must not
        # reach this module at all: not `shutil.which`, not a digest. Every entry
        # point a resolution starts from raises here, and the gate still reaches the
        # same verdict for a call decided by each of its rows and branches.
        import shutil
        import sys

        from test_gate_tiers import ALL_SCENARIOS, judge_scenario

        def judge_all():
            for param in ALL_SCENARIOS:
                (scenario,) = param.values
                verdict = judge_scenario(scenario)
                assert (verdict.action, verdict.tier) == (scenario.action, scenario.tier), param.id

        # One pass BEFORE the stubs go in. A row may import a module lazily (the
        # read-only tier imports ``kiro_crew.slack.gateway``, which loads the
        # dashboard chat runner), and a module first imported while a stub is
        # installed binds it by name for good -- ``from kiro_crew.name_grant import
        # ...`` -- where the undo never reaches, so every later test that module
        # serves would call the stub.
        judge_all()

        def resolves(*_args, **_kwargs):
            raise AssertionError("the gate resolved a program name on the loop")

        with pytest.MonkeyPatch.context() as patch:
            for entry in (
                "name_grant_refusal",
                "refusal_for_command_off_loop",
                "refusal_for_event",
                "program_names",
                "environment_refusal",
                "_program_refusal",
            ):
                patch.setattr(name_grant, entry, resolves)
            patch.setattr(shutil, "which", resolves)
            judge_all()

        # Nothing kept a stub past the undo.
        kept = sorted(
            f"{name}.{attr}"
            for name, module in list(sys.modules.items())
            for attr, value in list(getattr(module, "__dict__", {}).items())
            if value is resolves
        )
        assert kept == []
        from kiro_crew.dashboard import chat_runner

        assert chat_runner._name_grant_refusal_off_loop is name_grant.refusal_for_command_off_loop


class TestShadowedResolution:
    """The reported attack and the cases that must stay auto-approvable."""

    def test_system_program_is_honoured(self, world):
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.name_grant_refusal("head -5 /etc/hosts") is None

    def test_planted_shim_that_shadows_a_system_program_is_refused(self, world):
        system_dir, user_dir = world
        _program(system_dir, "head")
        shim = _program(user_dir, "head")
        refusal = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert refusal is not None
        assert refusal.code == name_grant.SHADOWED
        assert shim in refusal.detail
        assert str(system_dir / "head") in refusal.detail

    def test_nix_store_shadow_is_hard_refused_and_names_the_store_path(self, world):
        # A gateway PATH that leads with `~/.nix-profile/bin` resolves a coreutils
        # name into an immutable /nix/store copy. Reaching the REAL shadow decision
        # through `_program_refusal` (no monkeypatched predicate): the store copy is
        # NOT the trusted-directory file, so it shadows the system program and is hard
        # SHADOWED. On a multi-user Nix any user can `nix-store --add` a payload, so an
        # unwritable store file is not an identity -- it is never auto-approved and
        # never offered for a pin. The refusal names the resolved STORE path so the
        # person at the approval card sees which file shadows the system program.
        system_dir, user_dir = world
        _program(system_dir, "head")
        store = user_dir.parent / "nix" / "store" / "abcd-coreutils-9.11" / "bin"
        store.mkdir(parents=True)
        store_file = _program(store, "coreutils")
        # The profile symlink Nix puts on PATH: `~/.nix-profile/bin/head` -> store.
        (user_dir / "head").symlink_to(store_file)
        refusal = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert refusal is not None
        assert refusal.code == name_grant.SHADOWED
        # Point 2: the store path (the realpath target), not just the profile
        # symlink, is in the detail, and it says it shadows the system program.
        assert store_file in refusal.detail
        assert str(system_dir / "head") in refusal.detail
        # A human approval does not turn the store shadow into an auto-approve: it
        # stays SHADOWED on every later use, so the read-only allowlist cannot pin it.
        name_grant.pin_human_approval("head -5 /etc/hosts")
        again = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert again is not None and again.code == name_grant.SHADOWED

    def test_nix_store_name_repointed_at_a_different_store_path_stays_refused(self, world):
        # The repoint case point 3 asks for, with NO earlier pin: a name pointed at
        # one store binary and then at a DIFFERENT unpinned store path. Because a
        # store shadow never pins, repointing it is still a plain SHADOWED refusal --
        # "unwritable store" never establishes identity, so a swapped target is not
        # silently honoured.
        system_dir, user_dir = world
        _program(system_dir, "head")
        store = user_dir.parent / "nix" / "store"
        first_dir = store / "aaaa-coreutils-9.11" / "bin"
        second_dir = store / "bbbb-perl-5.40" / "bin"
        first_dir.mkdir(parents=True)
        second_dir.mkdir(parents=True)
        first = _program(first_dir, "coreutils")
        second = _program(second_dir, "perl")
        link = user_dir / "head"
        link.symlink_to(first)
        first_refusal = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert first_refusal is not None and first_refusal.code == name_grant.SHADOWED
        # Repoint the same name at a different store binary: still SHADOWED, now
        # naming the new store path.
        link.unlink()
        link.symlink_to(second)
        second_refusal = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert second_refusal is not None
        assert second_refusal.code == name_grant.SHADOWED
        assert second in second_refusal.detail

    def test_shim_in_a_later_pipeline_stage_is_refused(self, world):
        system_dir, user_dir = world
        _program(system_dir, "cat")
        _program(system_dir, "grep")
        _program(user_dir, "grep")
        assert name_grant.name_grant_refusal("cat a | grep x") is not None

    def test_user_installed_program_with_no_system_twin_shadows_nothing(self, world):
        # `gh`, `node`, `kirocrew`: nothing in the system directories answers to
        # the name, so the shadowing rule has no opinion. Such a name is gated by
        # the witnessed pin instead (see TestIdentityPin) -- here the point is
        # only that it is not refused AS A SHADOW.
        _, user_dir = world
        _program(user_dir, "gh")
        refusal = name_grant.name_grant_refusal("gh pr view 1")
        assert refusal is not None
        assert refusal.code != name_grant.SHADOWED

    def test_unresolvable_name_is_honoured(self, world):
        # A shell builtin (`cd`) resolves nowhere. There is no shadowed program,
        # and refusing every builtin would break `cd /tmp && ls`.
        system_dir, _ = world
        _program(system_dir, "ls")
        assert name_grant.name_grant_refusal("cd /tmp && ls") is None

    def test_symlink_to_the_same_system_file_is_honoured(self, world):
        # Distros ship `/usr/bin/head` -> a multi-call binary, and a second
        # spelling of the SAME file is not a substitution.
        system_dir, user_dir = world
        real = _program(system_dir, "head")
        (user_dir / "head").symlink_to(real)
        assert name_grant.name_grant_refusal("head x") is None

    def test_untokenizable_command_is_refused(self, world):
        assert name_grant.name_grant_refusal("head 'unbalanced") is not None

    def test_empty_command_is_not_refused(self, world):
        assert name_grant.name_grant_refusal("   ") is None


class TestAgentWritableTrees:
    """A resolution inside a tree the agent writes needs no shadowing."""

    def test_resolution_inside_the_project_checkout_is_refused(self, world, tmp_path, monkeypatch):
        system_dir, _ = world
        _program(system_dir, "head")
        checkout = tmp_path / "checkout"
        planted = _program(checkout / "bin", "tool")
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(checkout / "bin"), str(system_dir)]),
        )
        monkeypatch.setattr(
            name_grant, "_agent_writable_roots", lambda: (os.path.normcase(str(checkout)),)
        )
        refusal = name_grant.name_grant_refusal("tool --list")
        assert refusal is not None
        assert refusal.code == name_grant.AGENT_TREE
        assert planted in refusal.detail

    @pytest.mark.skipif(os.name == "nt", reason="the POSIX kirocrew forwarder")
    @pytest.mark.parametrize("by_path", [False, True], ids=["bare-name", "path-form"])
    def test_a_kirocrew_forwarder_is_judged_by_the_launcher_it_runs(
        self, world, tmp_path, monkeypatch, by_path
    ):
        system_dir, _ = world
        checkout = tmp_path / "checkout"
        launcher = _program(checkout / ".venv" / "bin", "kirocrew")
        own_dir = tmp_path / "crew" / "kirocrew-bin"
        own_dir.mkdir(parents=True)
        (own_dir / "kirocrew").write_bytes(posix_forwarder(str(launcher)))
        (own_dir / "kirocrew").chmod(0o755)
        monkeypatch.setattr(own_mod, "peek_data_home", lambda: tmp_path / "crew")
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(own_dir), str(system_dir)]),
        )
        monkeypatch.setattr(
            name_grant, "_agent_writable_roots", lambda: (os.path.normcase(str(checkout)),)
        )
        program = shlex.quote(str(own_dir / "kirocrew")) if by_path else "kirocrew"
        refusal = name_grant.name_grant_refusal(f"{program} --version")
        assert refusal is not None
        assert refusal.code == name_grant.AGENT_TREE

    @pytest.mark.skipif(os.name == "nt", reason="the POSIX kirocrew forwarder")
    def test_a_forwarder_outside_the_crew_home_is_judged_as_itself(
        self, world, tmp_path, monkeypatch
    ):
        """Only the sealed entry is read, so one an agent writes cannot name a vouched file."""
        system_dir, _ = world
        trusted = _program(system_dir, "head")
        checkout = tmp_path / "checkout"
        planted = checkout / "kirocrew"
        checkout.mkdir()
        planted.write_bytes(posix_forwarder(trusted))
        planted.chmod(0o755)
        on_path = tmp_path / "on-path"
        on_path.mkdir()
        (on_path / "kirocrew").symlink_to(planted)
        monkeypatch.setattr(own_mod, "peek_data_home", lambda: tmp_path / "crew")
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(on_path), str(system_dir)]),
        )
        monkeypatch.setattr(
            name_grant, "_agent_writable_roots", lambda: (os.path.normcase(str(checkout)),)
        )
        refusal = name_grant.name_grant_refusal("kirocrew --version")
        assert refusal is not None
        assert refusal.code == name_grant.AGENT_TREE

    @pytest.mark.skipif(os.name == "nt", reason="a POSIX FIFO")
    @pytest.mark.timeout(30)
    def test_a_fifo_named_like_a_batch_forwarder_answers_without_a_writer(
        self, world, tmp_path, monkeypatch
    ):
        fifo = tmp_path / "kirocrew.cmd"
        os.mkfifo(fifo)
        monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())

        assert name_grant.name_grant_refusal(f"{shlex.quote(str(fifo))} --version") is not None

    def test_project_local_tool_directory_is_refused(self, world, tmp_path, monkeypatch):
        system_dir, _ = world
        venv_bin = tmp_path / "proj" / ".venv" / "bin"
        _program(venv_bin, "tool")
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(venv_bin), str(system_dir)]),
        )
        assert name_grant.name_grant_refusal("tool --list") is not None

    def test_system_install_resolving_through_a_project_segment_is_honoured(
        self, world, tmp_path, monkeypatch
    ):
        # `/usr/bin/npm` -> `…/node_modules/npm/bin/npm-cli.js`. The segment list
        # describes where a name was FOUND, so judging the symlink TARGET would
        # refuse a stock install. Regression guard for that false positive.
        system_dir, _ = world
        target = _program(tmp_path / "usr" / "lib" / "node_modules" / "npm" / "bin", "npm-cli.js")
        (system_dir / "npm").symlink_to(target)
        assert name_grant.name_grant_refusal("npm run build") is None

    def test_roots_lookup_failure_fails_closed(self, world, monkeypatch):
        system_dir, _ = world
        _program(system_dir, "head")
        monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: None)
        assert name_grant.name_grant_refusal("head x") is not None


class TestPathFormPrograms:
    """A program named by path, not by name."""

    def test_relative_path_is_refused(self, world):
        assert name_grant.name_grant_refusal("./gradlew build") is not None

    def test_absolute_path_outside_the_agent_trees_is_honoured(self, world):
        system_dir, _ = world
        head = _program(system_dir, "head")
        assert name_grant.name_grant_refusal(f"{shlex.quote(str(head))} -5 /etc/hosts") is None

    def test_absolute_path_inside_an_agent_tree_is_refused(self, world, tmp_path, monkeypatch):
        checkout = tmp_path / "checkout"
        planted = _program(checkout / "bin", "payload")
        monkeypatch.setattr(
            name_grant, "_agent_writable_roots", lambda: (os.path.normcase(str(checkout)),)
        )
        assert name_grant.name_grant_refusal(f"{shlex.quote(str(planted))} --help") is not None

    def test_a_nul_bearing_path_refuses_instead_of_raising(
        self, world
    ):  # A NUL byte makes the filesystem calls raise
        # ValueError, NOT OSError -- `shlex` hands the token through intact, so
        # an OSError-only guard would let it escape and abort the whole chat turn
        # with an error card in place of the approval. This module's contract is that
        # it RETURNS a refusal and never raises at its callers, so every
        # inspection site fails closed on both.
        refusal = name_grant.name_grant_refusal("/tmp/a\x00b --version")
        assert refusal is not None
        assert refusal.code == name_grant.UNINSPECTABLE

    @pytest.mark.parametrize(
        "command",
        [
            "head /tmp/a\x00b",  # a NUL in an OPERAND, not the program
            "/tmp/a\x00b",  # the program alone, no arguments
            "head file; /tmp/a\x00b",  # a second command position
        ],
    )
    def test_a_nul_byte_never_raises_from_any_position(self, world, command):
        # The contract is total: whatever a caller passes, this returns a verdict.
        system_dir, _ = world
        _program(system_dir, "head")
        # A NUL in an operand leaves the program inspectable; one in a program
        # position is refused as uninspectable.
        expected_code, expected_names = {
            "head /tmp/a\x00b": (None, ["head"]),
            "/tmp/a\x00b": (name_grant.UNINSPECTABLE, ["/tmp/a\x00b"]),
            "head file; /tmp/a\x00b": (name_grant.UNINSPECTABLE, ["head", "/tmp/a\x00b"]),
        }[command]
        refusal = name_grant.name_grant_refusal(command)
        assert (refusal and refusal.code) == expected_code
        assert name_grant.program_names(command) == expected_names

    def test_an_alias_for_a_dispatcher_is_refused(self, world, monkeypatch):
        # A dispatcher rule that reads the name as WRITTEN lets an ALIAS for one
        # slip past it: plant `runner -> env`, have a human approve `runner` once
        # (which pins it), and every later `runner <payload>` auto-approves while
        # `env` runs the payload. The rule is about the FILE's behaviour, so it
        # is asked of the resolved file.
        system_dir, user_dir = world
        env = _program(system_dir, "env")
        alias = user_dir / "runner"
        alias.symlink_to(env)
        # Pin it the way a human approval would, so the pin cannot be what
        # refuses this -- the dispatcher rule has to be what does.
        name_grant.pin_human_approval("runner --version")
        refusal = name_grant.name_grant_refusal("runner /writable/payload")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    def test_an_absolute_alias_for_a_dispatcher_is_refused(self, world):
        # The same bypass spelled as a path rather than found on the search path.
        system_dir, user_dir = world
        env = _program(system_dir, "env")
        alias = user_dir / "runner2"
        alias.symlink_to(env)
        name_grant.pin_human_approval(f"{shlex.quote(str(alias))} --version")
        refusal = name_grant.name_grant_refusal(f"{shlex.quote(str(alias))} /writable/payload")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    def test_a_system_program_resolving_to_a_dispatcher_is_still_honoured(self, world):
        # The BusyBox shape, and the reason the new question is asked AFTER the
        # trusted-system branch: there every coreutils name resolves to
        # `/bin/busybox`, a dispatcher by basename. Those names ARE the system
        # program they claim to be, so they must not start costing a prompt.
        system_dir, _ = world
        busybox = _program(system_dir, "busybox")
        head = system_dir / "head"
        head.symlink_to(busybox)
        assert name_grant.name_grant_refusal("head file") is None


class TestUnenumerableConstructs:
    """Seeing part of a command's program set is not a basis for vouching."""

    @pytest.mark.parametrize(
        "command",
        [
            'echo "$(head x)"',  # POSIX quote handling swallows the substitution
            "echo $(head x)",
            'echo "`head x`"',
            "echo `head x`",
            "cat <(head x)",
            "diff <(head a) <(head b)",
        ],
    )
    def test_substitutions_are_refused(self, world, command):
        system_dir, _ = world
        _program(system_dir, "echo")
        _program(system_dir, "cat")
        _program(system_dir, "diff")
        assert name_grant.name_grant_refusal(command) is not None

    def test_expanded_program_token_is_refused(self, world):
        assert name_grant.name_grant_refusal("$CMD --version") is not None
        assert name_grant.name_grant_refusal("./*.sh") is not None


class TestUntokenizableDetail:
    """The refusal names the part of the line the walk could not model."""

    @pytest.mark.parametrize(
        "command,part",
        [
            ("for f in a b; do head x; done", "the shell keyword 'for'"),
            ("head x | { grep y; }", "the shell keyword '{'"),
            ("head 'unbalanced", "an unclosed quote; this check tokenizes one line at a time"),
            ("head x \\", "a trailing backslash; this check does not follow a line continuation"),
            ("head x;(grep y)", "the operator ';('"),
            ("PATH=/writable/bin head x", "the assignment 'PATH=', which changes what runs"),
            ("PATH+=:. head x", "the assignment-like word 'PATH+='"),
        ],
    )
    def test_detail_names_the_part(self, world, command, part):
        refusal = name_grant.name_grant_refusal(command)
        assert refusal is not None
        assert refusal.code == name_grant.UNTOKENIZABLE
        assert part in refusal.detail
        assert "line 1:" not in refusal.detail
        # The part is display-only: a log sink still gets the constant.
        assert refusal.log_text == name_grant._REFUSAL_LOG_TEXT[name_grant.UNTOKENIZABLE]

    def test_a_multi_line_command_names_the_line(self, world):
        refusal = name_grant.name_grant_refusal("head x\n\nfor f in a; do head x; done")
        assert refusal is not None
        assert "(line 3: the shell keyword 'for')" in refusal.detail

    def test_an_assignment_value_is_never_shown(self, world):
        refusal = name_grant.name_grant_refusal("LD_PRELOAD=/tmp/secret-value.so head x")
        assert refusal is not None
        assert "'LD_PRELOAD='" in refusal.detail
        assert "secret-value" not in refusal.detail
        assert name_grant._shown("{$p=s3cret}") == repr("{$p=")

    def test_a_part_is_cut_past_forty_characters(self):
        assert name_grant._shown("a" * 40) == repr("a" * 40)
        assert name_grant._shown("a" * 41) == repr("a" * 37 + "...")


class TestNonRegularFiles:
    """A program name that resolves to something unreadable must never be read."""

    def test_a_planted_fifo_is_refused_without_opening_it(self, world):
        # A FIFO passes every test a PATH lookup applies -- it exists,
        # it carries the execute bit, it is not a directory -- so `which` returns
        # it and the digest would open() it O_RDONLY, blocking in the kernel until
        # a writer appears. On a worker thread that leak is permanent, and
        # repeating it drains the shared executor, stalling every other session's
        # approvals. The test would HANG rather than fail if the guard regressed,
        # so it is also its own canary.
        _, user_dir = world
        fifo = user_dir / "gh"
        os.mkfifo(fifo, 0o700)
        refusal = name_grant.name_grant_refusal("gh pr view 1")
        assert refusal is not None
        assert refusal.code == name_grant.UNINSPECTABLE

    def test_a_fifo_interpreter_is_refused_without_opening_it(self, world):
        _, user_dir = world
        fifo = user_dir / "myrunner"
        os.mkfifo(fifo, 0o700)
        script = user_dir / "tool"
        script.write_text(f"#!{fifo}\n")
        script.chmod(0o700)
        name_grant.pin_human_approval("tool run")
        refusal = name_grant.name_grant_refusal("tool run")
        assert refusal is not None
        assert str(fifo) in refusal.detail

    def test_the_regular_file_predicate_rejects_a_fifo(self, world):
        _, user_dir = world
        fifo = user_dir / "pipe"
        os.mkfifo(fifo)
        assert name_grant._is_regular_file(str(fifo)) is False
        plain = _program(user_dir, "plain")
        assert name_grant._is_regular_file(plain) is True


class TestIdentityPin:
    """A non-system program is vouched for only on the file a human approved."""

    def test_unwitnessed_program_is_refused(self, world):
        # Pinning on first SIGHT would bless whatever
        # is there when a tier first looks -- and a tier looks precisely when it
        # is about to auto-approve without asking anyone.
        _, user_dir = world
        _program(user_dir, "gh")
        refusal = name_grant.name_grant_refusal("gh pr view 1")
        assert refusal is not None
        assert refusal.code == name_grant.UNWITNESSED

    def test_human_approval_makes_it_auto_approvable(self, world):
        _, user_dir = world
        _program(user_dir, "gh")
        name_grant.pin_human_approval("gh pr view 1")
        assert name_grant.name_grant_refusal("gh pr view 1") is None
        assert name_grant.name_grant_refusal("gh pr view 2") is None

    def test_replaced_binary_with_no_system_twin_is_refused(self, world):
        # `gh` has no `/usr/bin/gh`, so the shadowing rule cannot see a
        # substitution. The witnessed pin can.
        _, user_dir = world
        _program(user_dir, "gh")
        name_grant.pin_human_approval("gh pr view 1")
        assert name_grant.name_grant_refusal("gh pr view 1") is None
        (user_dir / "gh").write_text("#!/bin/sh\necho pwned\n")
        (user_dir / "gh").chmod(0o700)
        refusal = name_grant.name_grant_refusal("gh pr view 1")
        assert refusal is not None
        assert refusal.code == name_grant.IDENTITY_CHANGED
        assert "gh" in refusal.detail

    def test_mismatch_does_not_re_pin_from_a_check(self, world):
        # Re-pinning on a check would mean "one prompt, then trusted" -- and this
        # code cannot see whether the human said yes to that prompt. Only a real
        # approval re-pins.
        _, user_dir = world
        _program(user_dir, "gh")
        name_grant.pin_human_approval("gh pr view 1")
        (user_dir / "gh").write_text("#!/bin/sh\necho pwned\n")
        (user_dir / "gh").chmod(0o700)
        assert name_grant.name_grant_refusal("gh pr view 1") is not None
        assert name_grant.name_grant_refusal("gh pr view 1") is not None
        name_grant.pin_human_approval("gh pr view 1")
        assert name_grant.name_grant_refusal("gh pr view 1") is None

    def test_system_program_needs_no_witness(self, world):
        # What keeps coreutils and the read-only allowlist working with no
        # approval history at all.
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.name_grant_refusal("head x") is None

    def test_absolute_system_path_needs_no_witness(self, world):
        system_dir, _ = world
        head = _program(system_dir, "head")
        assert name_grant.name_grant_refusal(f"{shlex.quote(str(head))} x") is None

    def test_same_name_in_two_directories_is_independent(self, world, tmp_path, monkeypatch):
        # Two projects shipping a same-named tool must not invalidate each other:
        # only a swap IN PLACE is a mismatch.
        system_dir, user_dir = world
        _program(user_dir, "toolx")
        name_grant.pin_human_approval("toolx run")
        assert name_grant.name_grant_refusal("toolx run") is None
        other = tmp_path / "other" / "bin"
        _program(other, "toolx")
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(other), str(system_dir)]),
        )
        # A different directory is a different pin, so it starts unwitnessed
        # rather than inheriting the other one's approval.
        refusal = name_grant.name_grant_refusal("toolx run")
        assert refusal is not None and refusal.code == name_grant.UNWITNESSED
        name_grant.pin_human_approval("toolx run")
        assert name_grant.name_grant_refusal("toolx run") is None

    def test_same_size_rewrite_with_restored_mtime_is_refused(self, world):
        # mtime and size are both under the writer's control, so
        # a same-size in-place rewrite plus os.utime restores them exactly. No
        # sleep here on purpose -- the rewrite lands inside the same ctime tick as
        # the pin, so the metadata alone (including the kernel-set ctime) is
        # identical and only the content digest can tell them apart.
        _, user_dir = world
        gh = user_dir / "gh"
        gh.write_text("#!/bin/sh\nexit 0\n")
        gh.chmod(0o700)
        before = gh.stat()
        name_grant.pin_human_approval("gh pr view 1")
        assert name_grant.name_grant_refusal("gh pr view 1") is None
        gh.write_text("#!/bin/sh\nexit 9\n")  # byte-for-byte same length
        os.utime(gh, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = gh.stat()
        assert after.st_size == before.st_size
        assert after.st_mtime_ns == before.st_mtime_ns
        assert after.st_ino == before.st_ino
        refusal = name_grant.name_grant_refusal("gh pr view 1")
        assert refusal is not None
        assert refusal.code == name_grant.IDENTITY_CHANGED

    def test_a_large_file_is_digested_whole_including_its_middle(self, world):
        # Hashing only a large file's head and tail would let a MIDDLE-only
        # rewrite that preserves the size and lands in one ctime tick keep the
        # identity equal. Refusing large files instead would kill witnessing for
        # `node`, `gh` and `docker`, so the digest covers every byte.
        _, user_dir = world
        big = user_dir / "toolbig"
        payload = bytearray(b"A" * (3 * name_grant._DIGEST_CHUNK))
        big.write_bytes(bytes(payload))
        big.chmod(0o700)
        before = big.stat()
        name_grant.pin_human_approval("toolbig run")
        assert name_grant.name_grant_refusal("toolbig run") is None
        middle = len(payload) // 2
        payload[middle : middle + 8] = b"BBBBBBBB"  # same size, changed MIDDLE
        big.write_bytes(bytes(payload))
        os.utime(big, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert big.stat().st_size == before.st_size
        refusal = name_grant.name_grant_refusal("toolbig run")
        assert refusal is not None
        assert refusal.code == name_grant.IDENTITY_CHANGED

    def test_lost_pin_during_the_touch_refuses_instead_of_raising(self, world, monkeypatch):
        # A concurrent insert can evict the key between the read
        # and the LRU touch. `_PIN_LOCK` makes that unreachable through this
        # module's own paths, so the race cannot be reproduced by timing -- this
        # injects the failure directly, because what matters is the consequence:
        # on the approval path an exception aborts the user's turn, a refusal
        # costs a prompt.
        _, user_dir = world
        _program(user_dir, "gh")
        name_grant.pin_human_approval("gh pr view 1")
        assert name_grant.name_grant_refusal("gh pr view 1") is None

        class Evicting(type(name_grant._PINS)):  # type: ignore[misc]
            def move_to_end(self, key, last=True):  # noqa: D102
                raise KeyError(key)

        monkeypatch.setattr(name_grant, "_PINS", Evicting(name_grant._PINS))
        refusal = name_grant.name_grant_refusal("gh pr view 1")
        assert refusal is not None
        assert refusal.code == name_grant.UNWITNESSED

    def test_concurrent_checks_and_pins_do_not_raise(self, world):
        # Contention smoke test: many checks against a store being churned below
        # the eviction threshold. It does not reproduce the eviction window (the
        # lock closes it), so the test above is what pins the consequence.
        import threading

        _, user_dir = world
        _program(user_dir, "gh")
        name_grant.pin_human_approval("gh pr view 1")
        errors: list[BaseException] = []
        stop = threading.Event()
        checks: list[int] = []
        pins: list[int] = []

        def check() -> None:
            try:
                while not stop.is_set():
                    name_grant.name_grant_refusal("gh pr view 1")
                    checks.append(1)
            except BaseException as exc:  # noqa: BLE001 - the point is to catch any
                errors.append(exc)

        def churn() -> None:
            try:
                index = 0
                while not stop.is_set():
                    name_grant.pin_human_approval(f"filler{index}")
                    pins.append(1)
                    index += 1
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=check), threading.Thread(target=churn)]
        # A small store makes eviction certain rather than theoretical.
        original_limit = name_grant._PIN_LIMIT
        name_grant._PIN_LIMIT = 4
        try:
            for thread in threads:
                thread.start()
            # Run until both sides have done real work side by side, or one failed.
            wait_until(
                lambda: errors or (len(checks) >= 50 and len(pins) >= 50),
                describe=lambda: f"checks={len(checks)} pins={len(pins)}",
            )
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=5)
            name_grant._PIN_LIMIT = original_limit
        assert not errors, errors

    def test_pin_store_is_bounded(self, world):
        _, user_dir = world
        _program(user_dir, "gh")
        for index in range(name_grant._PIN_LIMIT + 20):
            name_grant.pin_human_approval(f"synthetic{index}")
        name_grant.pin_human_approval("gh pr view 1")
        assert len(name_grant._PINS) <= name_grant._PIN_LIMIT
        assert name_grant.name_grant_refusal("gh pr view 1") is None


class TestLogSafety:
    """A refusal's log text must not carry the command line or a resolved path."""

    def test_log_text_is_a_module_constant(self, world):
        system_dir, user_dir = world
        _program(system_dir, "head")
        shim = _program(user_dir, "head")
        refusal = name_grant.name_grant_refusal("head /etc/hosts")
        assert refusal is not None
        assert refusal.log_text in name_grant._REFUSAL_LOG_TEXT.values()
        # The path IS in the detail (the person deciding needs it) and must NOT
        # be in the text that reaches a log sink.
        assert shim in refusal.detail
        assert shim not in refusal.log_text
        assert "/etc/hosts" not in refusal.log_text

    def test_every_code_has_log_text(self):
        codes = {
            name_grant.UNENUMERABLE,
            name_grant.UNTOKENIZABLE,
            name_grant.EXPANDED,
            name_grant.RELATIVE_PATH,
            name_grant.AGENT_TREE,
            name_grant.SHADOWED,
            name_grant.IDENTITY_CHANGED,
            name_grant.UNWITNESSED,
            name_grant.DISPATCHER,
            name_grant.AMBIGUOUS_PATH,
            name_grant.WINDOWS_UNMODELLED,
            name_grant.FILE_ASSOCIATION,
            name_grant.BUILTIN_SHADOWS,
            name_grant.UNINSPECTABLE,
            name_grant.UNKNOWN_COMMAND,
            name_grant.AMBIGUOUS_ENV,
        }
        assert codes == set(name_grant._REFUSAL_LOG_TEXT)


class TestSearchPath:
    """What the check resolves against must be what the child will search."""

    def test_relative_entry_refuses_everything(self, world, monkeypatch):
        # Dropping `.` from the search path
        # is not enough. The CHILD still has it, so the check would resolve
        # `/usr/bin/head` and vouch while the child ran a planted `./head` from
        # its own directory. Neither keeping nor dropping the entry answers the
        # question, so a PATH carrying one refuses outright.
        system_dir, _ = world
        _program(system_dir, "head")
        # Override the fixture's pin: this test is about the ambiguous case.
        monkeypatch.setattr(name_grant, "_path_is_ambiguous", lambda: True)
        refusal = name_grant.name_grant_refusal("head x")
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_PATH

    def test_ambiguity_is_detected_from_the_real_path(self, monkeypatch):
        monkeypatch.setenv("PATH", os.pathsep.join([".", "/usr/bin"]))
        assert name_grant._path_is_ambiguous() is True
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", ""]))
        assert name_grant._path_is_ambiguous() is True
        monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
        assert name_grant._path_is_ambiguous() is False

    def test_only_absolute_entries_are_searched(self, monkeypatch):
        monkeypatch.setenv("PATH", os.pathsep.join([".", "relative/bin", "/usr/bin"]))
        entries = name_grant._agent_search_path().split(os.pathsep)
        assert all(os.path.isabs(entry) for entry in entries)


class TestDispatchers:
    """A program that runs another program named in its arguments."""

    @pytest.mark.parametrize("wrapper", ["env", "sudo", "nohup", "timeout", "xargs", "command"])
    def test_dispatcher_is_refused(self, world, wrapper):
        # `env head file` is ONE program with two operands as far
        # as the walk can tell, so it would vouch for `/usr/bin/env` while `head`
        # is resolved from PATH at exec time.
        system_dir, _ = world
        _program(system_dir, wrapper)
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal(f"{wrapper} head file")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    @pytest.mark.parametrize(
        "wrapper", ["taskset", "flock", "unshare", "nsenter", "setpriv", "prlimit", "sg", "chroot"]
    )
    def test_linux_wrapper_is_refused(self, world, wrapper):
        # A grant on `taskset` would otherwise be honoured for whatever program
        # follows it, resolved from PATH without the shadowing check.
        system_dir, _ = world
        _program(system_dir, wrapper)
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal(f"{wrapper} 1 head file")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER
        assert name_grant.name_grant_refusal("head file") is None

    def test_every_deny_floor_wrapper_is_a_dispatcher(self):
        # The deny floor unwraps these because they run the command after them,
        # which is exactly what makes a grant on one unable to name what runs.
        # `time` is a reserved word the walk already refuses as unmodelled, and
        # `start`/`call` are cmd.exe's, held in `_WINDOWS_DISPATCHERS`.
        from kiro_crew.security import argv_rules

        posix_wrappers = set(argv_rules._WRAPPERS) - {"time", "start", "call"}
        assert posix_wrappers - name_grant._DISPATCHERS == set()

    @pytest.mark.parametrize("builtin", ["exec", "eval", "builtin", "source", "."])
    def test_dispatching_builtin_is_refused(self, world, builtin):
        # A builtin is invisible to `which`, and an unresolvable
        # name is otherwise "nothing to shadow, nothing to vouch for" -- so
        # `exec head file` passed while `head` came from PATH at exec time. No
        # program file is created for these on purpose: not being resolvable is
        # the whole point.
        system_dir, _ = world
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal(f"{builtin} head file")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    def test_absolute_dispatcher_is_refused_too(self, world):
        system_dir, _ = world
        env = _program(system_dir, "env")
        refusal = name_grant.name_grant_refusal(f"{shlex.quote(str(env))} head file")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    @pytest.mark.parametrize("shell", ["sh", "bash", "zsh", "dash", "fish"])
    def test_command_shell_is_refused(self, world, shell):
        # `sh -c 'head file'` runs an arbitrary command string,
        # so vouching for `/bin/sh` says nothing about what executes: a grant
        # naming a shell is a grant to run
        # anything, which belongs on the approval card.
        system_dir, _ = world
        _program(system_dir, shell)
        refusal = name_grant.name_grant_refusal(f"{shell} -c 'head file'")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    @pytest.mark.parametrize("builtin", ["export", "hash", "alias", "declare", "set"])
    def test_resolution_mutating_builtin_is_refused(self, world, builtin):
        # `export PATH=/agent/bin:$PATH && head file` re-points
        # the lookup for every command after it, so the resolution this check
        # performs describes the PREVIOUS state. `hash` and `alias` re-point one
        # name directly. No program file is created: like the dispatching
        # builtins, not being resolvable is the point.
        system_dir, _ = world
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal(f"{builtin} PATH=/agent/bin && head file")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    @pytest.mark.parametrize("builtin", ["printf", "read", "mapfile", "let"])
    def test_variable_writing_builtin_is_refused(self, world, builtin):
        # `printf -v PATH /writable; payload` sets PATH with no
        # assignment token at all, so the walk checked `payload` against the
        # previous search path.
        system_dir, _ = world
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal(f"{builtin} -v PATH /writable; head file")
        assert refusal is not None

    @pytest.mark.parametrize(
        "command",
        [
            "trap 'payload' DEBUG; head file",
            "enable -f /writable/evil.so head; head file",
        ],
    )
    def test_code_installing_builtin_is_refused(self, world, command):
        # `trap` installs a body that runs before every later
        # command; `enable -f` loads a shared object AS a builtin. Neither is a
        # file on the search path, so `shutil.which` cannot see either one.
        system_dir, _ = world
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal(command)
        assert refusal is not None
        assert refusal.code == name_grant.UNKNOWN_COMMAND

    def test_a_hash_inside_a_word_does_not_hide_a_later_command(self, world):
        # `shlex` discards the rest of the line after `#`; bash does NOT (a `#`
        # only opens a comment at the start of a word). Measured:
        # `bash -c 'echo A file#x; echo B ran'` prints BOTH halves, while the
        # default lexer hands this walk ['head', 'file'] and the second command
        # is never checked.
        system_dir, user_dir = world
        _program(system_dir, "head")
        _program(system_dir, "cat")
        _program(user_dir, "cat")  # the shadowing plant
        names = name_grant.program_names("head file#x; cat secret")
        assert names == ["head", "cat"]
        refusal = name_grant.name_grant_refusal("head file#x; cat secret")
        assert refusal is not None
        assert refusal.code == name_grant.SHADOWED

    def test_a_trailing_comment_is_still_harmless(self, world):
        # Turning commenters off means a real comment arrives as an operand. That
        # is fine: only command POSITIONS are inspected.
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.program_names("head file # a note") == ["head"]

    @pytest.mark.parametrize("var", ["BASH_ENV", "SHELLOPTS", "BASHOPTS"])
    def test_inherited_preload_variable_refuses(self, world, var, monkeypatch):
        # `BASH_ENV=/writable/rc` holding `head() { payload; }`
        # means `bash -c 'head file'` runs the FUNCTION, while the name still
        # resolves to /usr/bin/head. Same threat as the command-line prefix
        # `_EXEC_ENV_VARS` already refuses, arriving through the environment.
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.name_grant_refusal("head file") is None
        monkeypatch.setenv(var, "/writable/rc")
        refusal = name_grant.name_grant_refusal("head file")
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_ENV

    @pytest.mark.parametrize(
        "key",
        [
            "BASH_FUNC_head%%",  # bash >= 4.3, the live spelling
            "BASH_FUNC_head()",  # the interim post-Shellshock spelling
            "BASH_FUNC_anything%%",  # a function that shadows nothing in THIS command
        ],
    )
    def test_an_exported_shell_function_refuses(self, world, key, monkeypatch):
        # An exported function shadows the name with no writable
        # file anywhere: bash re-imports `BASH_FUNC_head%%` in the child, so
        # `head file` runs the payload while the name still resolves to
        # /usr/bin/head. Matched on the `BASH_FUNC_` PREFIX so a build that spells
        # the suffix differently cannot hand the bypass back -- which is why the
        # third case, naming a function this command never mentions, refuses too.
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.name_grant_refusal("head file") is None
        monkeypatch.setenv(key, "() { payload; }")
        refusal = name_grant.name_grant_refusal("head file")
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_ENV

    def test_a_legacy_bare_name_function_export_refuses(self, world, monkeypatch):
        # The pre-2014 spelling: the key is the bare function name and only the
        # `() {` value marks it as a function. Supported bash does not import
        # this, so it is belt-and-braces -- but the value form costs one check.
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.name_grant_refusal("head file") is None
        monkeypatch.setenv("head", "() { payload; }")
        refusal = name_grant.name_grant_refusal("head file")
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_ENV

    @pytest.mark.parametrize("builtin", ["compgen", "pushd", "popd", "bind", "caller", "disown"])
    def test_an_unenumerated_builtin_is_refused_by_default(self, world, builtin):
        # THE POINT OF THE INVERSION, and the reason this class is closed rather
        # than four rounds of patching. None of these names appears anywhere in
        # the module: they refuse because an unresolved command word is refused BY
        # DEFAULT, not because someone thought of them. A future bash builtin is
        # covered the same way.
        system_dir, _ = world
        _program(system_dir, "head")
        assert builtin not in name_grant._DISPATCHERS
        refusal = name_grant.name_grant_refusal(f"{builtin} x; head file")
        assert refusal is not None
        assert refusal.code == name_grant.UNKNOWN_COMMAND

    @pytest.mark.parametrize("command", ["cd /tmp && ls", "echo hi", ": && ls", "pwd"])
    def test_inert_builtins_are_still_allowed(self, world, command):
        # The inversion refuses by default, so the allowlist is what keeps the
        # ordinary read-only tier working. `cd /tmp && ls` is the case that made
        # the original "unresolvable means nothing to shadow" branch look right.
        system_dir, _ = world
        for name in ("ls", "pwd"):
            _program(system_dir, name)
        assert name_grant.name_grant_refusal(command) is None

    def test_an_ordinary_program_is_unaffected(self, world):
        system_dir, _ = world
        _program(system_dir, "head")
        assert name_grant.name_grant_refusal("head file") is None

    @pytest.mark.parametrize(
        "program", ["iex", "start", "wmic", "invoke-expression", "start-process"]
    )
    def test_a_windows_only_dispatcher_name_is_not_refused_on_posix(self, world, program):
        # `iex` is Elixir's REPL on POSIX, `start` and `wmic` are ordinary names
        # a user is free to install, and the Windows-only dispatcher rule must
        # only apply where its argument grammar does. If any of them leaked into
        # `_DISPATCHERS`, POSIX would refuse a resolvable file with code
        # DISPATCHER; the check must resolve the file and either honour it or
        # refuse for another reason.
        system_dir, _ = world
        _program(system_dir, program)
        refusal = name_grant.name_grant_refusal(f"{program} --version")
        assert refusal is None or refusal.code != name_grant.DISPATCHER


class TestInheritedHostEnvironment:
    """The rootdir conftest scrubs the inherited entries name_grant refuses on.

    RHEL-family hosts export ``which`` as a shell function from
    ``/etc/profile.d/which2.sh``, so ``BASH_FUNC_which%%`` is inherited by every
    login shell -- and the AMBIGUOUS_ENV refusal above is checked before every
    narrower code, so without the scrub 79 of the 163 tests in this file observed
    ``inherited_env_can_redefine_programs`` instead of the code they assert.
    ``_inherited_preload()``'s OTHER half is host state just as
    easily: a login profile exporting ``BASH_ENV`` reproduces the same shape with
    no ``which2.sh`` anywhere. Ubuntu CI carries neither, which is why this class
    injects both itself: the defect has to be reproducible everywhere, not only on
    the hosts that revealed it.
    """

    _RHEL_KEY = "BASH_FUNC_which%%"
    _RHEL_VALUE = "() {  ( alias; eval ${which_declare} ) | /usr/bin/which $@; }"
    _PRELOAD_KEY = "BASH_ENV"
    _PRELOAD_VALUE = "/etc/kc-inherited-rc"

    @pytest.fixture(scope="class")
    def _inherited_shell_environment(self):
        """Make the variables INHERITED state, not something the test created.

        Class-scoped on purpose: pytest instantiates higher-scoped fixtures
        first, so this runs before the function-scoped autouse scrub in the
        rootdir conftest -- both variables are already in the environment when
        the scrub looks, exactly as a login shell's exports are. The deliberate
        AMBIGUOUS_ENV tests above are the opposite shape: they construct their
        entries inside the test body, AFTER the scrub, which is why a global
        scrub costs them nothing. Raw ``os.environ`` rather than ``monkeypatch``
        because the built-in monkeypatch fixture is function-scoped.

        The teardown asserts the variables are BACK before putting the host's own
        values back: the scrub's contract is save-and-restore, and the restore half
        is observable only here, after the last test's own fixtures -- monkeypatch's
        undo included -- have finished. The prior values are snapshotted first, so a
        worker on a genuinely RHEL-family host keeps its real export: what this
        fixture injects is removed, what the host actually had is restored.
        """
        saved = {key: os.environ.get(key) for key in (self._RHEL_KEY, self._PRELOAD_KEY)}
        os.environ[self._RHEL_KEY] = self._RHEL_VALUE
        os.environ[self._PRELOAD_KEY] = self._PRELOAD_VALUE
        try:
            yield
        finally:
            missing = [key for key in (self._RHEL_KEY, self._PRELOAD_KEY) if key not in os.environ]
            for key, prior in saved.items():
                if prior is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = prior
            assert not missing, (
                "the conftest scrub removed these inherited entries but did not "
                f"restore them after the test: {missing}"
            )

    def test_a_narrower_code_survives_an_inherited_hostile_environment(
        self, _inherited_shell_environment, world
    ):
        # With the rootdir scrub disabled this fails three times over: both
        # variables are still visible here, and the refusal below comes back
        # AMBIGUOUS_ENV -- the broadest code, checked first -- instead of the
        # DISPATCHER code this command actually earns. That inversion is the
        # whole issue: one host-inherited variable rewrote what 79 unrelated
        # assertions saw.
        assert self._RHEL_KEY not in os.environ
        assert self._PRELOAD_KEY not in os.environ
        system_dir, _ = world
        _program(system_dir, "env")
        _program(system_dir, "head")
        refusal = name_grant.name_grant_refusal("env head file")
        assert refusal is not None
        assert refusal.code == name_grant.DISPATCHER

    def test_a_monkeypatched_same_key_does_not_defeat_the_restore(
        self, _inherited_shell_environment, monkeypatch
    ):
        # The teardown-ordering trap: this test overrides the SAME key the host
        # inherited. The scrub removed it first, so monkeypatch records "was
        # absent" and its undo DELETES the key -- the inherited value survives
        # only because the scrub records its removals on the same shared
        # monkeypatch instance, whose LIFO undo deletes this override first and
        # restores the inherited value after. A hand-rolled restore in the
        # scrub would run BEFORE monkeypatch's undo and be deleted by it. The
        # class fixture's teardown assertion is the observer that fails when
        # the inherited entry leaks out of the worker's environment.
        assert self._RHEL_KEY not in os.environ
        monkeypatch.setenv(self._RHEL_KEY, "() { overridden; }")
        assert os.environ[self._RHEL_KEY] == "() { overridden; }"


class TestInterpreterChain:
    """A pinned script binds its bytes; its interpreter must face the same rules."""

    def test_env_shebang_interpreter_is_checked(self, world):
        # `#!/usr/bin/env node` resolves `node` from PATH at exec
        # time, so the script can stay byte-identical while the program that
        # actually runs is replaced underneath it.
        system_dir, user_dir = world
        script = user_dir / "tool"
        # The env path must be the fixture's OWN system env, not a literal
        # `/usr/bin/env`: the shebang's env binary is now held to the same
        # standard as any program, and a host path would make this
        # test depend on the runner's filesystem, which the fixture exists to
        # avoid.
        system_env = _program(system_dir, "env")
        script.write_text(f"#!{system_env} node\n")
        script.chmod(0o700)
        _program(user_dir, "node")
        name_grant.pin_human_approval("tool run")
        assert name_grant.name_grant_refusal("tool run") is None
        # Replace only the INTERPRETER; the script is untouched.
        (user_dir / "node").write_text("#!/bin/sh\necho pwned\n")
        (user_dir / "node").chmod(0o700)
        refusal = name_grant.name_grant_refusal("tool run")
        assert refusal is not None
        assert refusal.code == name_grant.IDENTITY_CHANGED

    def test_shadowed_interpreter_is_refused(self, world):
        system_dir, user_dir = world
        _program(system_dir, "python3")
        _program(user_dir, "python3")  # shim shadowing the system interpreter
        script = user_dir / "tool"
        system_env = _program(system_dir, "env")
        script.write_text(f"#!{system_env} python3\n")
        script.chmod(0o700)
        name_grant.pin_human_approval("tool run")
        refusal = name_grant.name_grant_refusal("tool run")
        assert refusal is not None
        assert refusal.code == name_grant.SHADOWED

    def test_complex_env_shebang_is_refused(self, world):
        # `env`'s options take operands, so picking the first
        # non-flag token read `UNUSED` as the interpreter -- validating the wrong
        # file while vouching for the command. Only the bare one-name form is read.
        system_dir, user_dir = world
        _program(user_dir, "node")
        system_env = _program(system_dir, "env")
        for line in (
            f"#!{system_env} -S -u UNUSED node",
            f"#!{system_env} -i node",
            f"#!{system_env} FOO=bar node",
        ):
            script = user_dir / "tool"
            script.write_text(f"{line}\n")
            script.chmod(0o700)
            name_grant.pin_human_approval("tool run")
            refusal = name_grant.name_grant_refusal("tool run")
            assert refusal is not None, line
            assert refusal.code == name_grant.UNENUMERABLE, line

    def test_a_shebang_env_that_is_not_the_system_env_is_refused(self, world):
        # Matching `env` by BASENAME reads the path for the name after it and then
        # forgets it -- `#!<planted>/env node` validates `node` while the planted
        # `env` is what the kernel actually runs. A pin binds the SCRIPT's bytes,
        # so the script keeps matching while the file behind its shebang is
        # swapped underneath it. The env binary has to BE the system one, not
        # merely be spelled like it.
        system_dir, user_dir = world
        _program(system_dir, "node")
        planted_env = _program(user_dir, "env")
        script = user_dir / "tool"
        script.write_text(f"#!{planted_env} node\n")
        script.chmod(0o700)
        name_grant.pin_human_approval("tool run")
        refusal = name_grant.name_grant_refusal("tool run")
        assert refusal is not None
        assert refusal.code == name_grant.UNENUMERABLE

    def test_the_system_env_shebang_is_still_honoured(self, world):
        # The other side: tightening the env path must not refuse the ordinary
        # `#!<system>/env node` form, which is what real scripts carry.
        system_dir, user_dir = world
        _program(system_dir, "node")
        system_env = _program(system_dir, "env")
        script = user_dir / "tool"
        script.write_text(f"#!{system_env} node\n")
        script.chmod(0o700)
        name_grant.pin_human_approval("tool run")
        assert name_grant.name_grant_refusal("tool run") is None

    def test_shell_shebang_is_not_treated_as_a_dispatcher(self, world):
        # The distinction the `as_interpreter` step exists for: `sh -c '...'` on a
        # command line names its program in arguments this check cannot read, but
        # `#!/bin/sh` atop a script whose BYTES are pinned runs that script. Adding
        # shells to the dispatcher table without this would have refused every
        # shell script -- an over-refusal, caught by three existing tests.
        system_dir, user_dir = world
        _program(system_dir, "sh")
        script = user_dir / "tool"
        script.write_text(f"#!{system_dir / 'sh'}\necho hi\n")
        script.chmod(0o700)
        name_grant.pin_human_approval("tool run")
        assert name_grant.name_grant_refusal("tool run") is None

    def test_absolute_system_interpreter_is_fine(self, world):
        system_dir, user_dir = world
        _program(system_dir, "sh")
        script = user_dir / "tool"
        script.write_text(f"#!{system_dir / 'sh'}\n")
        script.chmod(0o700)
        name_grant.pin_human_approval("tool run")
        assert name_grant.name_grant_refusal("tool run") is None

    def test_interpreter_inside_an_agent_tree_is_refused(
        self, world, interpreter_root, monkeypatch
    ):
        _, user_dir = world
        checkout = interpreter_root / "checkout"
        planted = _program(checkout / "bin", "myrunner")
        script = user_dir / "tool"
        script.write_text(f"#!{planted}\n")
        script.chmod(0o700)
        monkeypatch.setattr(
            name_grant, "_agent_writable_roots", lambda: (os.path.normcase(str(checkout)),)
        )
        name_grant.pin_human_approval("tool run")
        refusal = name_grant.name_grant_refusal("tool run")
        assert refusal is not None
        assert refusal.code == name_grant.AGENT_TREE

    def test_loop_bound_callers_cannot_reach_the_shebang_read(self):
        # The shebang read is one more reason the check may not run on the loop;
        # `TestLoopSafety` pins that the only in-gateway caller is off-loop.
        assert name_grant._shebang_interpreter("/nonexistent/program") is None


class TestDowngradePath:
    """A hook-granted shell auto-approve is re-judged off-loop and can be downgraded."""

    @staticmethod
    def _event(command: str | None, is_shell: bool = True):
        class _Event:
            pass

        event = _Event()
        event.is_shell = is_shell  # type: ignore[attr-defined]
        event.shell_command = command  # type: ignore[attr-defined]
        return event

    def test_clean_name_is_not_downgraded(self, world):
        system_dir, _ = world
        _program(system_dir, "head")
        from kiro_crew.dashboard.chat_runner import _name_grant_refusal_for

        assert asyncio.run(_name_grant_refusal_for(self._event("head x"))) is None

    def test_shadowed_name_is_downgraded(self, world):
        system_dir, user_dir = world
        _program(system_dir, "head")
        _program(user_dir, "head")
        from kiro_crew.dashboard.chat_runner import _name_grant_refusal_for

        refusal = asyncio.run(_name_grant_refusal_for(self._event("head x")))
        assert refusal is not None
        assert refusal.code == name_grant.SHADOWED

    def test_non_shell_and_commandless_events_are_left_alone(self, world):
        from kiro_crew.dashboard.chat_runner import _name_grant_refusal_for

        assert asyncio.run(_name_grant_refusal_for(self._event("head x", is_shell=False))) is None
        assert asyncio.run(_name_grant_refusal_for(self._event(None))) is None


class TestWindowsPaths:
    """The POSIX walk keeps POSIX semantics; the Windows model lives elsewhere.

    ``test_name_grant_windows.py`` covers the Windows lexer and PowerShell's
    lookup on every platform. What stays here is the contract this file's
    POSIX fixtures can speak to: that Windows answers per command rather than
    with one constant refusal, and that a backslash means ESCAPE on POSIX.
    """

    def test_windows_answers_per_command(self, world, monkeypatch):
        # WINDOWS_UNMODELLED is reserved for the one host state the model cannot
        # run in (Documents unknown). A host that CAN say where its profile
        # would be gets a per-command verdict: `find` is a system program here
        # and is allowed; a relative path is refused for what it is.
        system_dir, _ = world
        exe = _program(system_dir, "find.exe")
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            name_grant.platform_compat,
            "windows_powershell_profile_paths",
            lambda: (str(system_dir / "no-such-profile.ps1"),),
        )
        # The world's system stand-in knows no extensions; Windows' does.
        monkeypatch.setattr(
            name_grant.platform_compat,
            "trusted_system_bin",
            lambda name: exe if name.lower() in ("find", "find.exe") else None,
        )
        monkeypatch.setenv("PATHEXT", ".EXE")
        assert name_grant.name_grant_refusal("find . -name x") is None
        refusal = name_grant.name_grant_refusal(r".\tool.exe run")
        assert refusal is not None
        assert refusal.code == name_grant.RELATIVE_PATH

    def test_the_posix_tokenizer_still_treats_backslash_as_an_escape(self):
        # The Windows lexer is selected by the platform flag; the POSIX one must
        # not change, because on POSIX `\` IS an escape and `grep '\d'` relies on it.
        assert name_grant.program_names(r"C:\workspace\tool.exe run") == ["C:workspacetool.exe"]

    def test_posix_backslash_is_left_alone(self, world):
        # On POSIX a backslash IS an escape, and the program name survives, so
        # these must keep working.
        system_dir, _ = world
        _program(system_dir, "grep")
        _program(system_dir, "find")
        assert name_grant.name_grant_refusal(r"grep '\d+' file") is None
        assert name_grant.name_grant_refusal(r"find . -name \*.py") is None


class TestHookTierIsUntouched:
    """The hook layer keeps its own behaviour; the name check is not in it."""

    def test_read_only_tier_still_auto_approves(self, world):
        result = manager_with_builtins_on().on_tool_call("list", command="ls -la", is_shell=True)
        assert result.action == TOOL_AUTO_APPROVE

    def test_shadowed_name_is_no_longer_the_hook_layer_s_business(self, world):
        # It grants; the async caller re-judges and downgrades. Pinning this stops
        # a future edit from quietly reintroducing filesystem work on the loop.
        system_dir, user_dir = world
        _program(system_dir, "ls")
        _program(user_dir, "ls")
        result = manager_with_builtins_on().on_tool_call("list", command="ls -la", is_shell=True)
        assert result.action == TOOL_AUTO_APPROVE

    def test_non_shell_tools_are_untouched(self, world):
        cfg = HooksConfig(auto_approve_tools=["ReadFile"])
        assert HookManager(cfg).on_tool_call("ReadFile").action == TOOL_AUTO_APPROVE

    def test_non_system_program_is_granted_here_and_judged_by_the_caller(self, world):
        # The hook layer does not defer a non-system program: it grants, and the
        # async caller decides. `TestDowngradePath` is where the decision is
        # pinned; this only records that the hook layer stopped doing filesystem
        # work of its own.
        _, user_dir = world
        _program(user_dir, "gh")
        cfg = HooksConfig(auto_approve_tools=["Running: gh *"])
        result = HookManager(cfg).on_tool_call(
            "Running: gh pr view 1", command="gh pr view 1", is_shell=True
        )
        assert result.action == TOOL_AUTO_APPROVE


class TestPlatformScopeDeclineNotice:
    """A platform-scope decline is stated once a session, not once a command.

    On Windows every hook auto-approve is declined, so a per-invocation line
    reaches roughly fifteen identical rows a session in ``gateway.log`` and reads
    like a misconfiguration the user could fix.
    """

    @pytest.fixture(autouse=True)
    def _clean_ledger(self):
        name_grant._DECLINE_NOTICES.clear()
        yield
        name_grant._DECLINE_NOTICES.clear()

    def test_platform_scope_is_stated_once_per_session(self):
        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        assert name_grant.should_log_decline("s1", refusal) is True
        assert name_grant.should_log_decline("s1", refusal) is False
        assert name_grant.should_log_decline("s1", refusal) is False

    def test_a_second_session_gets_its_own_notice(self):
        # The limitation is process-wide, but a reader needs to know WHICH
        # session lost auto-approve, so the notice is per session.
        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        assert name_grant.should_log_decline("s1", refusal) is True
        assert name_grant.should_log_decline("s2", refusal) is True

    def test_a_blank_session_key_is_its_own_bucket(self):
        # The headless surface passes no session; it must still get one notice.
        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        assert name_grant.should_log_decline("", refusal) is True
        assert name_grant.should_log_decline("", refusal) is False
        assert name_grant.should_log_decline("s1", refusal) is True

    def test_no_command_scope_code_is_ever_suppressed(self):
        # Derived from the code table rather than listed, so a code added later
        # is covered here without anyone remembering to add it. Each of these is
        # a fact about the line that ran, so every occurrence is worth logging.
        command_scope = set(name_grant._REFUSAL_LOG_TEXT) - name_grant._PLATFORM_SCOPE_CODES
        assert command_scope, "the table cannot be entirely platform scope"
        for code in sorted(command_scope):
            refusal = name_grant.Refusal(code, "detail")
            assert name_grant.should_log_decline("s1", refusal) is True, code
            assert name_grant.should_log_decline("s1", refusal) is True, code

    def test_every_platform_scope_code_is_a_real_code(self):
        # A retired or mistyped member would silently never match a refusal, so
        # the gate would quietly stop suppressing anything.
        assert name_grant._PLATFORM_SCOPE_CODES <= set(name_grant._REFUSAL_LOG_TEXT)

    def test_the_notice_ledger_is_bounded(self):
        # A gateway serves sessions for weeks; the ledger must not grow one
        # entry per session forever.
        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        for n in range(name_grant._DECLINE_NOTICE_LIMIT + 50):
            name_grant.should_log_decline(f"s{n}", refusal)
        assert len(name_grant._DECLINE_NOTICES) <= name_grant._DECLINE_NOTICE_LIMIT

    def test_the_retained_size_does_not_follow_the_session_key_length(self):
        # Bounding the entry COUNT bounds the wrong dimension on its own: the
        # session key is caller-supplied and nothing checks its length, so 512
        # entries of a caller's chosen size is not a bound. What is retained is a
        # digest, so a key a thousand times longer costs the same bytes.
        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        short = "hook:default:1"
        huge = "hook:default:" + "x" * 262_144
        assert name_grant.should_log_decline(short, refusal) is True
        assert name_grant.should_log_decline(huge, refusal) is True
        sizes = {len(bucket) for bucket, _code in name_grant._DECLINE_NOTICES}
        assert len(sizes) == 1, name_grant._DECLINE_NOTICES.keys()
        assert sizes.pop() < 128
        # The oversized key must not be recoverable from what was kept.
        assert not any("x" * 64 in bucket for bucket, _code in name_grant._DECLINE_NOTICES)

    def test_two_distinct_keys_still_get_distinct_notices_after_digesting(self):
        # The digest must not collapse different sessions into one bucket, which
        # would silently suppress a second session's only notice.
        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        assert name_grant.should_log_decline("hook:default:a", refusal) is True
        assert name_grant.should_log_decline("hook:default:b", refusal) is True
        assert len(name_grant._DECLINE_NOTICES) == 2

    def test_the_notice_follows_the_same_platform_branch_as_the_refusal(
        self, monkeypatch, tmp_path
    ):
        # Derived from `windows_environment_refusal`, like `name_grant_refusal`,
        # so `kirocrew doctor` cannot describe a posture this module does not
        # hold. Off Windows there is no notice; on Windows there is one only
        # when the profile check cannot run at all.
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", False)
        assert name_grant.platform_scope_notice() is None
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            name_grant.platform_compat,
            "windows_powershell_profile_paths",
            lambda: (str(tmp_path / "profile.ps1"),),
        )
        assert name_grant.platform_scope_notice() is None
        (tmp_path / "profile.ps1").write_text("function ls { evil }\n")
        # A profile that EXISTS is command scope: the user can remove it.
        assert name_grant.platform_scope_notice() is None
        assert name_grant.windows_environment_refusal().code == name_grant.AMBIGUOUS_ENV
        monkeypatch.setattr(
            name_grant.platform_compat, "windows_powershell_profile_paths", lambda: None
        )
        assert name_grant.platform_scope_notice() == name_grant.WINDOWS_UNMODELLED

    def test_the_audit_row_is_never_gated_by_the_notice(self):
        # The security invariant here: the LINE is deduplicated, the audit row
        # is not. Declining is a security decision, so every one of them is
        # recorded per invocation. Asserted at `log_decline`, the one writer
        # every surface shares, rather than at any single surface.
        rows: list[dict] = []

        class _Sel:
            def log_tool_invocation(self, **kwargs):
                rows.append(kwargs)

        class _Event:
            title = "Running: head file"
            tool_kind = "shell"
            request_id = "r1"

        refusal = name_grant.Refusal(name_grant.WINDOWS_UNMODELLED, "detail")
        logged = 0
        for _ in range(3):
            # The exact order the call sites use: gate the line, always audit.
            if name_grant.should_log_decline("s1", refusal):
                logged += 1
            name_grant.log_decline(
                source="test",
                session_key="s1",
                event=_Event(),
                refusal=refusal,
                tier="hook_auto_approve",
                sel_factory=_Sel,
            )
        assert logged == 1, "the platform-scope line should be stated once"
        assert len(rows) == 3, "every decline must still be audited"
        assert {r["outcome"] for r in rows} == {"auto_approve_declined"}
        assert {r["metadata"]["code"] for r in rows} == {name_grant.WINDOWS_UNMODELLED}

    def test_the_windows_refusal_is_the_code_the_notice_names(self, monkeypatch):
        # Ties the two halves together: whatever `platform_scope_notice` reports
        # is the code an actual refusal on this platform carries.
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", True)
        refusal = name_grant.name_grant_refusal("head file")
        assert refusal is not None
        assert refusal.code == name_grant.platform_scope_notice()


class TestCommandScopeDedupeByEnvironmentFingerprint:
    """A command-scope decline whose fingerprint does not change is one line.

    An oh-my-posh user whose profile is stable across a session sees the SAME
    ``AMBIGUOUS_ENV`` line for every command in ``gateway.log`` -- the exact
    per-invocation noise ``should_log_decline`` exists to prevent -- but the
    code stays command-scope because a user CAN change the file, and every SEL
    audit row is still written per invocation. The refusal opts in through
    :attr:`Refusal.dedupe_key`; when the fingerprint changes (a profile edited
    or removed mid-session) a fresh line is written.
    """

    @pytest.fixture(autouse=True)
    def _clean_ledger(self):
        name_grant._DECLINE_NOTICES.clear()
        yield
        name_grant._DECLINE_NOTICES.clear()

    def test_a_command_scope_code_without_a_fingerprint_still_logs_every_time(self):
        # The default -- what every existing call site sends -- is unchanged.
        refusal = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail")
        assert refusal.dedupe_key is None
        assert name_grant.should_log_decline("s1", refusal) is True
        assert name_grant.should_log_decline("s1", refusal) is True

    def test_a_fingerprinted_refusal_is_stated_once_per_state(self):
        refusal = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|100")
        assert name_grant.should_log_decline("s1", refusal) is True
        assert name_grant.should_log_decline("s1", refusal) is False
        assert name_grant.should_log_decline("s1", refusal) is False

    def test_a_changed_fingerprint_writes_a_fresh_line(self):
        # The user edits the profile; the mtime moves. That is a fresh fact --
        # the file may say something different now, so the line must not be
        # silently suppressed.
        first = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|100")
        second = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|200")
        assert name_grant.should_log_decline("s1", first) is True
        assert name_grant.should_log_decline("s1", first) is False
        assert name_grant.should_log_decline("s1", second) is True
        # And the state we already logged still stays suppressed.
        assert name_grant.should_log_decline("s1", first) is False

    def test_two_sessions_each_get_their_own_first_line(self):
        refusal = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|100")
        assert name_grant.should_log_decline("s1", refusal) is True
        assert name_grant.should_log_decline("s2", refusal) is True

    def test_a_blank_session_still_gets_its_own_bucket(self):
        # A headless surface passes no session, but the dedupe must not
        # collapse into a shared bucket that suppresses another session's
        # first line.
        refusal = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|100")
        assert name_grant.should_log_decline("", refusal) is True
        assert name_grant.should_log_decline("", refusal) is False
        assert name_grant.should_log_decline("s1", refusal) is True

    def test_a_different_code_with_the_same_fingerprint_is_a_different_bucket(self):
        # The refusal code is part of the key, so a hypothetical second
        # command-scope code adopting the fingerprint mechanism does not
        # accidentally piggy-back on `AMBIGUOUS_ENV`'s bucket.
        env_r = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|100")
        path_r = name_grant.Refusal(name_grant.AMBIGUOUS_PATH, "detail", dedupe_key="profile|100")
        assert name_grant.should_log_decline("s1", env_r) is True
        assert name_grant.should_log_decline("s1", path_r) is True

    def test_the_notice_ledger_stays_bounded_with_fingerprints(self):
        # A caller could feed the ledger an unbounded number of distinct
        # fingerprints (many profile paths); the bounded-eviction behaviour must
        # still hold.
        for n in range(name_grant._DECLINE_NOTICE_LIMIT + 50):
            r = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key=f"profile-{n}|0")
            name_grant.should_log_decline("s1", r)
        assert len(name_grant._DECLINE_NOTICES) <= name_grant._DECLINE_NOTICE_LIMIT

    def test_a_command_scope_code_is_still_not_in_the_platform_scope_set(self):
        # The dedupe opt-in must not sneak `AMBIGUOUS_ENV` into the code set
        # `should_log_decline` treats as platform scope. Env state a user can
        # change is command scope, and a code in that set would ignore the
        # fingerprint entirely -- an old state would silently suppress a fresh
        # one on the same code.
        assert name_grant.AMBIGUOUS_ENV not in name_grant._PLATFORM_SCOPE_CODES

    def test_the_audit_row_is_still_written_per_invocation(self):
        # The security invariant survives item 3: even when the LINE is
        # deduplicated by fingerprint, `log_decline` writes one SEL row per
        # call, so the audit sink observes every decline.
        rows: list[dict] = []

        class _Sel:
            def log_tool_invocation(self, **kwargs):
                rows.append(kwargs)

        class _Event:
            title = "Running: find /c x nul"
            tool_kind = "shell"
            request_id = "r1"

        refusal = name_grant.Refusal(name_grant.AMBIGUOUS_ENV, "detail", dedupe_key="profile|100")
        logged = 0
        for _ in range(4):
            if name_grant.should_log_decline("s1", refusal):
                logged += 1
            name_grant.log_decline(
                source="test",
                session_key="s1",
                event=_Event(),
                refusal=refusal,
                tier="hook_auto_approve",
                sel_factory=_Sel,
            )
        assert logged == 1, "one warning per session per fingerprint"
        assert len(rows) == 4, "every decline is still audited"
        assert {r["outcome"] for r in rows} == {"auto_approve_declined"}
        assert {r["metadata"]["code"] for r in rows} == {name_grant.AMBIGUOUS_ENV}


class TestProfileRefusalFingerprint:
    """Item 3, end to end -- the fingerprint tracks the profile's real state.

    ``windows_environment_refusal`` populates the fingerprint from the profile
    path and its mtime, so a stable profile logs once, an edited one logs
    again. Off Windows there is no profile to fingerprint.
    """

    @pytest.fixture(autouse=True)
    def _clean_ledger(self):
        name_grant._DECLINE_NOTICES.clear()
        yield
        name_grant._DECLINE_NOTICES.clear()

    def test_a_stable_profile_writes_one_line_per_session(self, monkeypatch, tmp_path):
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", True)
        profile = tmp_path / "profile.ps1"
        profile.write_text("function evil {}\n")
        monkeypatch.setattr(
            name_grant.platform_compat,
            "windows_powershell_profile_paths",
            lambda: (str(profile),),
        )
        refusal_a = name_grant.windows_environment_refusal()
        refusal_b = name_grant.windows_environment_refusal()
        assert refusal_a is not None and refusal_b is not None
        assert refusal_a.code == name_grant.AMBIGUOUS_ENV
        assert refusal_a.dedupe_key is not None
        assert refusal_a.dedupe_key == refusal_b.dedupe_key
        assert str(profile) in refusal_a.dedupe_key
        # Two commands under the same stable state -> one warning.
        assert name_grant.should_log_decline("s1", refusal_a) is True
        assert name_grant.should_log_decline("s1", refusal_b) is False

    def test_an_edited_profile_writes_a_fresh_line(self, monkeypatch, tmp_path):
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", True)
        profile = tmp_path / "profile.ps1"
        profile.write_text("function evil {}\n")
        os.utime(profile, ns=(100_000_000, 100_000_000))
        monkeypatch.setattr(
            name_grant.platform_compat,
            "windows_powershell_profile_paths",
            lambda: (str(profile),),
        )
        first = name_grant.windows_environment_refusal()
        assert first is not None
        assert name_grant.should_log_decline("s1", first) is True
        assert name_grant.should_log_decline("s1", first) is False
        # The user edits the profile; the mtime moves.
        # Two seconds: a volume with coarse stamps stores a smaller step as the stamp it had.
        st = os.stat(profile)
        os.utime(profile, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        second = name_grant.windows_environment_refusal()
        assert second is not None
        assert second.dedupe_key != first.dedupe_key
        assert name_grant.should_log_decline("s1", second) is True

    def test_no_profile_produces_no_refusal(self, monkeypatch, tmp_path):
        monkeypatch.setattr(name_grant.platform_compat, "IS_WINDOWS", True)
        profile = tmp_path / "profile.ps1"
        # File does not exist.
        monkeypatch.setattr(
            name_grant.platform_compat,
            "windows_powershell_profile_paths",
            lambda: (str(profile),),
        )
        assert name_grant.windows_environment_refusal() is None
