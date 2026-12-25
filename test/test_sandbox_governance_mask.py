"""The OS-level sandbox mask covers the crew data home's governance tree.

``security.sensitive_home_dirs()`` is the agent-TOOL gate: it is what
``is_sensitive_path`` refuses for a file_read/file_write tool call. The dir lists in
``sandbox.py`` are a separate, OS-level gate, and a spawned shell command reaches a path
fenced only by the first one. These tests pin the reconciliation between them:

* every crew-home entry on the tool gate has one of three sandbox dispositions,
* the ceilings are exposed READ-ONLY rather than hidden, in every mode,
* the deliberate read-write exceptions are exactly the declared set, in every mode.

The third is the one worth failing loudly: an entry that quietly moves from "masked" to
"exception" is a ceiling the agent can rewrite again.

The Linux side is read from the spawn's :class:`~kiro_crew.sandbox_plan.ConfinementPlan`
(``sandbox._spawn_plan``), whose mask, seal and file lists are what the namespace
launcher is handed, and the launcher's own seal stage is driven with a recording libc.
The macOS side is read from the rendered Seatbelt profile.

The loaders' own refusals of a linked or aliased model file are in
``test_sandbox_governance_mask_model_loaders.py``.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from adopted_notes_helpers import adopted_notes_lift
from sandbox_governance_mask_helpers import _no_host_ssh_probe  # noqa: F401
from sandbox_governance_mask_helpers import _POSIX_ONLY
from test_sandbox_launcher_program import RecordingLibc, launch, refusal

from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan, security

#: The launcher program pins its targets as ``/proc/self/fd/<n>``, which only Linux has.
_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)

_MODES = ("standard", "cc", "strict")
_CREW_PREFIXES = (".kiro/crew", ".kirocrew")

_MS_BIND = 4096
_MS_REMOUNT = 32
_MS_RDONLY = 1


def _home() -> str:
    return os.path.expanduser("~")


def _crew_path(prefix: str, leaf: str) -> str:
    """Spell a crew-home target the way the production planner does.

    It joins a SINGLE relative string onto the home, so the forward slashes inside it
    survive and Windows gains exactly one native separator. Joining prefix and leaf as
    separate components instead adds a second one, and the resulting mixed-separator
    string matches nothing the plan carries.
    """
    return os.path.join(_home(), f"{prefix}/{leaf}")


def _launcher_sets(mode: str) -> tuple[set[str], set[str], set[str]]:
    """``(hidden_dirs, readonly, hidden_files)`` the namespace launcher is handed.

    The plan's ``sensitive_dirs`` are the trees the launcher bind-masks, ``readonly``
    the paths it seals read-only, and ``sensitive_files`` every path its file loop is
    offered.
    """
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    return set(plan.sensitive_dirs), set(plan.readonly), set(plan.sensitive_files)


def _crew_sensitive_paths() -> list[str]:
    """Absolute crew-data-home paths the tool gate declares sensitive."""
    home = _home()
    return [
        os.path.join(home, rel)
        for rel in security.sensitive_home_dirs()
        if rel.startswith(_CREW_PREFIXES)
    ]


def _sealed(path: str, readonly: set[str]) -> bool:
    """*path* is sealed read-only: named itself, or inside a read-only DIRECTORY bind.

    The endorsed copies of the read+write leaves sit inside ``config-provenance``,
    which every sandbox binds read-only as a directory, so no entry of their own is
    needed for the shell to be unable to write them.
    """
    return path in readonly or any(path.startswith(entry + os.sep) for entry in readonly)


def _expected_exceptions() -> set[str]:
    home = _home()
    return {
        os.path.join(home, f"{prefix}/{leaf}")
        for prefix in _CREW_PREFIXES
        for leaf in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    }


@pytest.mark.parametrize(
    ("leaf", "read_refused"),
    (
        # The canonical run records. Write-protected so an agent cannot rewrite the app
        # owner a cold continuation restores, and READABLE because a run's results are
        # the product working.
        ("subagents", False),
        # Its retained V1 companion, on the read+write floor instead: a legacy binding
        # record carries a raw session key, so the agent may not open one. The edit
        # refusal below is identical either way, which is why both leaves stay in one
        # test and only the read expectation is per-leaf.
        ("member-memory-bindings", True),
    ),
)
def test_run_authority_file_edits_are_refused_on_both_run_roots(
    tmp_path, monkeypatch, leaf, read_refused
):
    from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    target = tmp_path / leaf / "run-one" / "state.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"app":"original-app"}', encoding="utf-8")
    assert security.is_sensitive_path(str(target)) is read_refused
    assert security.is_sensitive_write_path(str(target))
    gate = HookManager(HooksConfig.from_dict({}))
    decision = gate.on_tool_call(
        "Edit run ownership",
        session_key="cli_chat",
        tool_kind="edit",
        raw_params={"path": str(target)},
    )
    assert decision.action == TOOL_DENY
    assert target.read_text(encoding="utf-8") == '{"app":"original-app"}'
    # The gateway's direct writer remains usable; this is not a host chmod.
    target.write_text('{"app":"gateway-app"}', encoding="utf-8")
    assert target.read_text(encoding="utf-8") == '{"app":"gateway-app"}'
    assert not security.is_sensitive_write_path(str(tmp_path / (leaf + "-notes") / "x"))


@pytest.mark.parametrize("mode", _MODES)
def test_member_memory_is_readable_but_not_writable_in_the_sandbox(mode: str) -> None:
    """Named-store integrity leaves reads, credentials and governance unchanged."""
    profile = sandbox._build_seatbelt_profile(mode)
    for prefix in _CREW_PREFIXES:
        memory = _crew_path(prefix, "memory_stores")
        token = _crew_path(prefix, "token_signing.key")
        policy = _crew_path(prefix, "security_policy.json")
        assert f'(deny file-read* (subpath "{memory}"))' not in profile
        assert f'(deny file-write* (literal "{memory}"))' in profile
        assert f'(deny file-write* (subpath "{memory}"))' in profile
        assert f'(deny file-link (subpath "{memory}"))' in profile
        assert security.is_sensitive_path(memory + "/member-one/memory.db")
        assert f'(deny file-read* (subpath "{token}"))' in profile
        assert f'(deny file-write* (subpath "{policy}"))' in profile


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
def test_linux_member_memory_is_sealed_without_a_hidden_view(mode: str) -> None:
    hidden, readonly, _files = _launcher_sets(mode)
    for prefix in _CREW_PREFIXES:
        memory = _crew_path(prefix, "memory_stores")
        assert memory not in hidden
        assert memory in readonly
        assert _crew_path(prefix, "token_signing.key") in hidden
        assert _crew_path(prefix, "security_policy.json") in readonly


class TestKeystonesAreSealedInEveryMode:
    """The ceiling files the issue named, on every backend the launcher feeds."""

    #: Named individually rather than looped from the module tuple: the point is that
    #: THESE paths are covered, so a test derived from the same tuple the production
    #: code reads would pass just as happily after someone emptied it.
    KEYSTONES = (
        "subagents",
        "member-memory-bindings",
        "security_policy.json",
        "admission_policy.json",
        "app_admission.json",
        "profiles",
        "denied_commands.json",
        "registry_trust.json",
        "computer_use.json",
        "oauth_endpoints.json",
        "aws_service_consent.json",
        # The owner's Shared Crew switch: a writable record would let an agent open
        # the Crew to other people on its next start.
        "shared_crew_preview.json",
        # Recorded consent to send conversation state to the external decision
        # provider. Same class: the seal is what makes "the owner consents to
        # the egress, never the agent" true.
        "decisions_consent.json",
        # The steering files each chat switched off: a writable record would let
        # an agent switch off, for its own chat, a rule the operator wrote.
        "chat_steering_off.json",
        # The owner's acknowledgement of the YOLO confirmation: a writable record
        # would let an agent pre-satisfy the confirmation the owner's YOLO pick shows.
        "yolo_ack.json",
        # The Browser Harness prefix the unsandboxed gateway executes: a write
        # would choose the interpreter and the Chromium the gateway runs.
        "browser-harness",
        # The app dev-mode authorization record: sealing it is what
        # makes the operator-attestation flag unforgeable from an agent shell
        # — a sandboxed process cannot mint a grant however the toggle was
        # spelled.
        "apps/.dev-grants.json",
        # The host-exec grant directory: a marker here authorizes running a "pod"
        # OUTSIDE the sandbox, so a writable (or renamable-around) grant would let an
        # agent authorize its own break-out. Only the gateway writes it.
        "host-exec-grants",
        # The worktree leftover receipts: a receipt authorizes deleting the folder at
        # a derived worktree path, so a writable one would let an agent have the
        # gateway delete the user's own folder. Only the gateway writes it.
        "worktree-leftovers",
        # The cloud launcher's config. Its `fargate.image` names the container a launch
        # runs and the task's execution role delivers the model credential into that
        # container, so a write here selects WHO RECEIVES the credential -- which is as
        # powerful as holding it. The file-tool gate alone is not enough: a sandboxed
        # shell's `open(..., "w")` never passes through it, so only the kernel denial
        # this list asserts makes "the owner chooses the image, never the agent" true
        # rather than intended.
        "cloud.json",
        # Downloaded model weights and the speech decoder. Each loader checks a pinned
        # digest and then reopens the file by name, so a sandboxed shell able to write
        # here could swap the bytes in between. The file-edit gate refuses the edit;
        # only the kernel denial asserted here refuses the shell's.
        "models",
    )

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    @pytest.mark.parametrize("leaf", KEYSTONES)
    def test_linux_seals_the_ceiling_read_only(self, mode: str, prefix: str, leaf: str) -> None:
        hidden, readonly, _files = _launcher_sets(mode)
        target = _crew_path(prefix, leaf)

        assert target in readonly, f"{leaf} is writable through the {mode} sandbox"
        # Hiding a ceiling inverts its effect: an absent policy file resolves to the
        # permissive standalone default, and a script cron's ``boot_platform()`` runs
        # inside this namespace.
        assert target not in hidden, f"{leaf} must stay READABLE, not be masked"

    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    @pytest.mark.parametrize("leaf", KEYSTONES)
    def test_macos_denies_writes_to_the_ceiling(self, mode: str, prefix: str, leaf: str) -> None:
        profile = sandbox._build_seatbelt_profile(mode)
        target = _crew_path(prefix, leaf)

        assert f'(deny file-write* (literal "{target}"))' in profile
        assert f'(deny file-write* (subpath "{target}"))' in profile
        # A hardlink at a non-denied path would otherwise reach the same inode.
        assert f'(deny file-link (subpath "{target}"))' in profile
        assert f'(deny file-read* (subpath "{target}"))' not in profile

    def test_the_model_weights_seal_has_a_target_on_a_fresh_install(self) -> None:
        """Linux binds only a path that exists, and ``models`` is absent until the first
        download finishes, so without pre-creation the seal above would be skipped for
        every sandbox started before then -- the window it exists to close.
        """
        assert "models" in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES

    @_POSIX_ONLY
    def test_a_symlinked_models_leaf_refuses_the_spawn(self, tmp_path, monkeypatch):
        target = tmp_path / "models"
        outside = tmp_path / "outside"
        outside.mkdir()
        target.symlink_to(outside, target_is_directory=True)
        monkeypatch.setattr(sandbox, "_sealable_absent_ceilings", lambda: ([str(target)], []))

        with pytest.raises(sandbox.SandboxCeilingUnsealable):
            sandbox._materialize_sealable_ceilings()

        assert target.is_symlink(), "the operator must replace the refused link"

    def test_a_real_models_directory_is_accepted(self, tmp_path, monkeypatch):
        target = tmp_path / "models"
        target.mkdir()
        weights = target / "weights.gguf"
        weights.write_bytes(b"gateway-owned weights")
        monkeypatch.setattr(sandbox, "_sealable_absent_ceilings", lambda: ([str(target)], []))

        assert sandbox._materialize_sealable_ceilings() == []
        assert weights.read_bytes() == b"gateway-owned weights"

    @pytest.mark.parametrize("platform", ("darwin", "win32"))
    def test_delegated_models_overlap_uses_its_named_reason(self, tmp_path, monkeypatch, platform):
        home = tmp_path / "crew"
        target = home / "models"
        target.mkdir(parents=True)
        monkeypatch.setattr(sandbox, "config_dir", lambda: home)
        monkeypatch.setattr(sandbox, "_resolved_kiro_agents_targets", lambda: [])
        monkeypatch.setattr(sandbox, "kiro_internal_sandbox_enabled", lambda: True)
        monkeypatch.setattr(sandbox.sys, "platform", platform)

        assert "models" in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES
        assert "models" in sandbox._DELEGATED_OVERLAP_LEAF_REASONS
        reason = sandbox.delegated_workspace_exposes_sealed_target(str(target))
        assert reason is not None
        assert "sealed model weights" in reason
        assert "digest-pinned loader" in reason
        assert sandbox.delegated_workspace_exposes_sealed_target(str(tmp_path / "project")) is None

    @_LINUX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    def test_the_seal_survives_a_file_shaped_ceiling(
        self, mode: str, tmp_path, monkeypatch
    ) -> None:
        """The read-only stage must not require a directory.

        ``security_policy.json`` is a plain file. Requiring a directory skips it
        silently -- no error, and the ceiling stays writable. The stage pins its
        target by descriptor and accepts ANY kind of object there, so the mode's own
        plan, handed to the launcher's seal stage, binds the FILE over itself and then
        remounts that bind read-only.
        """
        monkeypatch.setenv("HOME", str(tmp_path))
        ceiling = tmp_path / ".kiro" / "crew" / "security_policy.json"
        ceiling.parent.mkdir(parents=True)
        ceiling.write_text("{}", encoding="utf-8")
        plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
        assert str(ceiling) in plan.readonly
        libc = RecordingLibc()
        run = launch(tmp_path, sandbox_plan.namespace_payload(plan), libc=libc)

        assert refusal(sandbox_launcher_program.seal_readonly, run) is None
        on_ceiling = [c for c in libc.calls if c.target_path == os.path.realpath(ceiling)]
        assert len(on_ceiling) == 2, "the ceiling file was not bound and sealed"
        bind, seal = on_ceiling
        # Pinned by descriptor: the mount names the object the pin classified, never
        # the path a second lookup would reach.
        assert bind.target.startswith(b"/proc/self/fd/")
        assert bind.flags == _MS_BIND
        assert bind.source_id == bind.target_id == (ceiling.stat().st_dev, ceiling.stat().st_ino)
        sealing = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
        assert seal.flags & sealing == sealing


class TestAbsentRegistryTrustIsSealedByPrecreation:
    """The read-only seal binds an ABSENT ``registry_trust.json``, not just a present one.

    ``mount(2)`` cannot target a path that does not exist, so the read-only seal
    skips an absent leaf and leaves the data-home name writable — the state of
    every install before the operator's first grant. Materialising ``{}`` before
    the spawn closes it, and that is only sound because the leaf clears both
    precreation criteria: an empty document reads as no grants, and a stale sealed
    read fails toward the credential-free tier.
    """

    def test_the_leaf_is_precreated_read_only(self) -> None:
        # Membership in the READONLY-file precreation list is what gives the seal a
        # name to bind on a fresh install; without it the absent leaf is creatable
        # from inside the namespace, which is the write the ceiling listing denies.
        assert "registry_trust.json" in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES
        assert "registry_trust.json" in sandbox._CREW_READONLY_LEAVES
        # Not on the hidden precreation list: hiding a ceiling restores the
        # permissive default, the wrong direction for a read-only leaf.
        assert "registry_trust.json" not in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES

    def test_an_empty_document_reads_as_no_grants(self, tmp_path, monkeypatch) -> None:
        """Criterion 1: the ``{}`` the launcher materialises means what an absent file means."""
        from kiro_crew.apps import registry_trust as rt
        from kiro_crew.apps.registry_pipeline import sources
        from kiro_crew.config import loader

        path = tmp_path / "registry_trust.json"
        monkeypatch.setattr(loader, "registry_trust_path", lambda: path)
        # The tolerant reader reaches the keystone through
        # ``registry_trust.read_registry_trust_strict``, which binds
        # ``registry_trust_path`` at its own module scope, so point that binding at
        # the temp keystone too.
        monkeypatch.setattr(rt, "registry_trust_path", lambda: path)

        assert sources._granted_owner_repos() == frozenset()  # absent
        path.write_text(sandbox._EMPTY_CEILING_DOCUMENT.decode("utf-8"), encoding="utf-8")
        assert sources._granted_owner_repos() == frozenset()  # the sealed ``{}`` stub

        # Negative control: a real grant is honoured, so the empty read above is a
        # property of the EMPTY document, not of the reader ignoring the file.
        path.write_text(
            json.dumps(
                {
                    "version": sources._REGISTRY_TRUST_VERSION,
                    "owner_trusted": ["https://example.com/x/y.git"],
                }
            ),
            encoding="utf-8",
        )
        assert "https://example.com/x/y.git" in sources._granted_owner_repos()


class TestSecretsAreMaskedInEveryMode:
    """Crew-home leaves with no in-sandbox reader are bind-masked, not merely sealed."""

    MASKED = (
        "token_signing.key",
        "refresh_chains.json",
        "kas",
        "mcp-apps",
        "ledger",
        # Same model as ledger, two parties: the worker agent carries the full file
        # toolset, so an unmasked work-ledger lets it reach any conductor's records.
        "work-ledger",
        # Each crewmate's rules, goals and DM binding: written by the gateway on a
        # person's action and read by nothing in a sandbox.
        "member-records",
        "backup",
        "browser-cookies.txt",
        "playwright-storage-state.json",
        "playwright-extension-token",
        "ops_mission_control_secrets.json",
        "whatsapp",
        "apps/aws-control/data",
        "transfer-staging",
        "file-diff-cache",
        "file-snapshots",
        # Kept beside it until no host still holds data under it.
        "aws-control-staging",
        "workspace/md-notebook/pat",
        "data.sqlite3",
        "data.sqlite3-wal",
        "data.sqlite3-shm",
        "data.sqlite3-journal",
    )

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    @pytest.mark.parametrize("leaf", MASKED)
    def test_linux_masks_it(self, mode: str, prefix: str, leaf: str) -> None:
        hidden, _readonly, files = _launcher_sets(mode)
        target = _crew_path(prefix, leaf)

        # Both lists, because the child classifies by kind: a file entry reaching only
        # the directory loop is skipped by its ``isdir`` guard and stays readable.
        assert target in hidden, f"{leaf} readable through the {mode} sandbox"
        assert target in files, f"{leaf} would be skipped if it is a file"

    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    @pytest.mark.parametrize("leaf", MASKED)
    def test_macos_denies_reads(self, mode: str, prefix: str, leaf: str) -> None:
        """Both the subpath and the literal spelling deny read and hardlink.

        A subpath rule covers the entry when it is a directory; the literal spelling
        covers it when it is a plain file. Whether subpath alone reaches a plain-file
        anchor is not exercised here, so the leaf carries both spellings in every
        direction -- matching the write deny, which already emits both.
        """
        profile = sandbox._build_seatbelt_profile(mode)
        target = _crew_path(prefix, leaf)

        assert f'(deny file-read* (subpath "{target}"))' in profile
        assert f'(deny file-link (subpath "{target}"))' in profile
        assert f'(deny file-read* (literal "{target}"))' in profile
        assert f'(deny file-link (literal "{target}"))' in profile

    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    @pytest.mark.parametrize("leaf", MASKED)
    def test_macos_denies_writes_too(self, mode: str, prefix: str, leaf: str) -> None:
        """A read deny alone leaves the secret OVERWRITABLE.

        The Linux launcher binds an empty dir/file over the target, which blocks both
        directions in one rule. Seatbelt does not, and forging ``token_signing.key``
        needs no read at all -- so the read deny on its own is not the control it looks
        like. Both spellings, because whether a subpath rule alone reaches a plain-file
        anchor is not checked against the kernel here: the literal is redundant if
        subpath covers files and load-bearing if it does not.
        """
        profile = sandbox._build_seatbelt_profile(mode)
        target = _crew_path(prefix, leaf)

        assert f'(deny file-write* (subpath "{target}"))' in profile
        assert f'(deny file-write* (literal "{target}"))' in profile


class TestTheReconciliationIsComplete:
    """No crew-home entry on the tool gate is left with no sandbox disposition."""

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    def test_every_crew_sensitive_path_is_masked_sealed_or_a_declared_exception(
        self, mode: str
    ) -> None:
        hidden, readonly, _files = _launcher_sets(mode)
        exceptions = _expected_exceptions()

        unaccounted = [
            path
            for path in _crew_sensitive_paths()
            if path not in hidden and not _sealed(path, readonly) and path not in exceptions
        ]
        assert not unaccounted, (
            "crew-home paths the tool gate fences but the OS sandbox does not, and that "
            f"are not declared exceptions either: {unaccounted}"
        )

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    def test_the_read_write_exceptions_are_exactly_the_declared_set(self, mode: str) -> None:
        """A path drifting into the exception set is a ceiling the agent can rewrite.

        ``run`` is expected on the read-only list rather than fully read-write: it holds
        the launcher itself, so it must stay readable, and the voice-runtime rules
        already seal it. Every other exception is genuinely unrestricted.
        """
        hidden, readonly, _files = _launcher_sets(mode)
        unrestricted = {
            path
            for path in _crew_sensitive_paths()
            if path not in hidden and not _sealed(path, readonly)
        }
        declared = _expected_exceptions()

        assert (
            unrestricted <= declared
        ), f"undeclared read-write crew paths in {mode}: {sorted(unrestricted - declared)}"
        for path in declared - unrestricted:
            assert (
                path in readonly
            ), f"{path} is declared an exception but is neither read-write nor sealed"

    def test_the_exception_set_names_only_paths_the_tool_gate_fences(self) -> None:
        """An exception for a path nothing fences is dead weight that reads as a hole."""
        home = _home()
        fenced = {os.path.join(home, rel) for rel in security.sensitive_home_dirs()}

        for path in _expected_exceptions():
            assert path in fenced, f"{path} is exempted from a gate that never covered it"

    def test_the_three_dispositions_do_not_overlap(self) -> None:
        hidden = set(sandbox._CREW_HIDDEN_LEAVES)
        readonly = set(sandbox._CREW_READONLY_LEAVES)
        visible = set(sandbox._CREW_SANDBOX_VISIBLE_LEAVES)

        assert not hidden & readonly
        assert not hidden & visible
        assert not readonly & visible

    def test_every_non_hidden_leaf_is_classified_for_a_foreign_child(self) -> None:
        """A new VISIBLE/READONLY leaf must be classified before it can ship.

        ``adapter_hidden_credential_dirs`` masks the whole read-gate floor for an
        ENFORCED harness and then subtracts ``crew_host_runtime_leaves()``. So every
        leaf this module lets a sandboxed process read is one of two things to a
        FOREIGN harness's child: safe to hand over, or a credential to keep back.

        The two lists are written out rather than one being the complement of the
        other, and this is the pin that makes that pay. Under a complement an
        unclassified leaf would default to READABLE and reach a self-approving
        third-party binary with nothing reading as wrong. Here it appears in neither
        list, this fails, and the author has to choose a side.

        Both directions are asserted. Completeness catches the leaf nobody
        classified; disjointness catches the leaf classified twice, where the mask's
        contents would otherwise depend on which list won.
        """
        source = set(sandbox._CREW_SANDBOX_VISIBLE_LEAVES) | set(sandbox._CREW_READONLY_LEAVES)
        readable = set(sandbox._CREW_CHILD_READABLE_LEAVES)
        withheld = set(sandbox._CREW_CHILD_WITHHELD_LEAVES)

        assert not readable & withheld, (
            "a crew leaf is both child-readable and withheld: " f"{sorted(readable & withheld)}"
        )
        assert source - (readable | withheld) == set(), (
            "unclassified crew leaf(es) -- a sandboxed process may read them, so each "
            "must be declared either safe for a foreign harness's child or withheld "
            f"as credential-bearing: {sorted(source - (readable | withheld))}"
        )
        assert (readable | withheld) - source == set(), (
            "classified leaf(es) that no disposition list declares, so the "
            f"classification covers nothing: {sorted((readable | withheld) - source)}"
        )

    def test_the_child_readable_set_is_exactly_what_the_accessor_publishes(self) -> None:
        """The pin above governs the accessor, not just the constant beside it.

        ``crew_host_runtime_leaves()`` is what ``tool_gate`` actually subtracts from
        the mask. If it ever stopped returning the pinned list -- recomputing a
        complement, filtering, or reordering into a different set -- the pin would go
        on passing while the mask changed underneath it.
        """
        assert set(sandbox.crew_host_runtime_leaves()) == set(sandbox._CREW_CHILD_READABLE_LEAVES)
        assert not set(sandbox.crew_host_runtime_leaves()) & set(
            sandbox._CREW_CHILD_WITHHELD_LEAVES
        )

    def test_the_browser_engine_is_a_top_level_readonly_leaf(self) -> None:
        """A nested leaf can be bypassed by renaming its writable parent.

        The Linux bind mount follows the moved parent, leaving the original path
        free for an agent-planted replacement. A top-level leaf has no extra
        agent-writable ancestor inside the data home. The retired browser CLI's
        ``playwright-cli`` leaf is gone with the CLI: nothing the gateway executes
        lives there any more, and the doctor only reports a leftover directory.
        """
        assert "browser-harness" in sandbox._CREW_READONLY_LEAVES
        assert "browser-harness" in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES
        assert "tools/browser-harness" not in sandbox._CREW_READONLY_LEAVES
        assert "playwright-cli" not in sandbox._CREW_READONLY_LEAVES
        assert "playwright-cli" not in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES
        assert "playwright-cli" not in sandbox._CREW_CHILD_READABLE_LEAVES

    @pytest.mark.parametrize("mode", _MODES)
    def test_every_mode_carries_the_derived_set(self, mode: str) -> None:
        """The governance tree is masked at every level, the way ``.vault`` already is.

        A per-mode carve-out here would mean ``standard`` — the default — leaves the
        ceiling exposed, which is the configuration almost every install runs.
        """
        listing = {
            "standard": sandbox._STANDARD_DIRS,
            "cc": sandbox._CC_DIRS,
            "strict": sandbox._STRICT_DIRS,
        }[mode]

        for entry in sandbox._CREW_HIDDEN_DIRS:
            assert entry in listing, f"{entry} missing from the {mode} dir list"


class TestARelocatedDataHomeIsCoveredToo:
    """``KIROCREW_HOME`` outside ``$HOME`` must not escape the mask.

    Every dir-list entry is ``$HOME``-relative and joined with ``Path.home()``, so a
    managed fleet that relocates the data home would otherwise get no rule at all for the
    real governance tree — the ceiling left writable on exactly the installs most likely
    to have one.

    The expected target comes from ``config_dir()`` rather than from ``tmp_path`` spelled
    by hand: the resolver creates the directory and can resolve through a symlink, which
    is the ordinary case on macOS.
    """

    @staticmethod
    def _relocate(monkeypatch, tmp_path) -> str:
        from kiro_crew.config.paths import config_dir

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "relocated-crew"))
        return str(config_dir())

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    def test_the_launcher_masks_the_resolved_secret_leaves(self, mode, tmp_path, monkeypatch):
        root = self._relocate(monkeypatch, tmp_path)
        hidden, _readonly, files = _launcher_sets(mode)

        target = os.path.join(root, "token_signing.key")
        assert target in hidden, f"a relocated data home is unmasked in {mode}"
        # Both lists, because the child classifies by kind and this leaf is a file.
        assert target in files

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize(
        "leaf", ("security_policy.json", "subagents", "member-memory-bindings")
    )
    def test_the_launcher_seals_the_resolved_ceiling(self, mode, tmp_path, monkeypatch, leaf):
        root = self._relocate(monkeypatch, tmp_path)
        hidden, readonly, _files = _launcher_sets(mode)

        target = os.path.join(root, leaf)
        assert target in readonly, f"a relocated ceiling is writable in {mode}"
        assert target not in hidden, "it must stay readable — masking a ceiling removes it"

    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize(
        "leaf", ("security_policy.json", "subagents", "member-memory-bindings")
    )
    def test_the_seatbelt_profile_covers_the_resolved_paths(
        self, mode, tmp_path, monkeypatch, leaf
    ):
        root = self._relocate(monkeypatch, tmp_path)
        profile = sandbox._build_seatbelt_profile(mode)

        ceiling = os.path.join(root, leaf)
        secret = os.path.join(root, "token_signing.key")
        assert f'(deny file-write* (literal "{ceiling}"))' in profile
        assert f'(deny file-write* (subpath "{ceiling}"))' in profile
        assert f'(deny file-read* (subpath "{ceiling}"))' not in profile
        assert f'(deny file-read* (subpath "{secret}"))' in profile

    def test_the_default_layout_adds_no_duplicate_rule(self, monkeypatch, tmp_path):
        """De-duplication: where the two spellings match textually, no second rule."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "x" / ".kiro" / "crew"))
        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path / "x"))

        assert sandbox._relocated_crew_targets(("security_policy.json",)) == []

    def test_a_resolution_failure_never_breaks_a_spawn(self, monkeypatch):
        """A spawn must not fail because the data home could not be resolved."""

        def _boom() -> object:
            raise RuntimeError("no home")

        monkeypatch.setattr(sandbox.Path, "home", staticmethod(_boom))
        assert sandbox._relocated_crew_targets(("security_policy.json",)) == []


class TestThirdPartyCredentialsKeepTheirExistingTiering:
    """The reconciliation must not quietly re-tier the non-crew credential entries."""

    def test_standard_still_exposes_the_developer_workflow_dirs(self) -> None:
        """``standard`` deliberately leaves ``.aws``/``.kube`` readable.

        Masking them here would break an ordinary build running in the default mode; the
        crew governance tree is masked at every level precisely because nothing
        legitimate reads it.
        """
        assert ".aws" not in sandbox._STANDARD_DIRS
        assert ".kube" not in sandbox._STANDARD_DIRS
        assert ".aws" in sandbox._CC_DIRS
        assert ".aws" in sandbox._STRICT_DIRS

    @pytest.mark.parametrize("mode", _MODES)
    def test_the_macos_write_deny_does_not_reach_the_refreshable_dirs(
        self, mode: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``.aws`` is masked but must stay WRITABLE, renames included, in every spelling.

        A tool refreshing a cached token writes a temp file and renames it over the old
        one, so neither the crew-home write deny nor the unlink deny that holds the other
        credential trees at their paths reaches ``.aws``: not under ``$HOME``, not its
        exposed ``config``, not under a pod's remapped home. ``.gnupg`` and ``.docker``
        take the unlink deny and still no write deny. Without this the scoping is free to
        erode into a blanket rule.
        """
        pod_home = "/pods/x/os-home"
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv("KIROCREW_OS_HOME", pod_home)
        profile = sandbox._build_seatbelt_profile(mode)
        lines = profile.splitlines()

        leaves = (".aws", ".gnupg", ".docker")
        in_home = {leaf: os.path.join(_home(), leaf) for leaf in leaves}
        in_pod = {leaf: os.path.normpath(os.path.join(pod_home, leaf)) for leaf in leaves}
        for spelled in (in_home, in_pod):
            assert not [line for line in lines if "file-write" in line and spelled[".aws"] in line]
            for leaf in (".gnupg", ".docker"):
                assert f'(deny file-write* (subpath "{spelled[leaf]}"))' not in profile
                assert f'(deny file-write-unlink (subpath "{spelled[leaf]}"))' in profile

    @pytest.mark.parametrize("mode", _MODES)
    def test_the_macos_unlink_deny_names_only_the_tier_credential_dirs(
        self, mode: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The unlink deny names the tier's credential trees and nothing else.

        Those are the tier list's entries less the exempt ones, the crew-home leaves and
        the desktop app's cookie jars (write-sealed like the vault), each named once under
        ``$HOME`` and once under a pod's remapped home.
        """
        pod_home = "/pods/x/os-home"
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv("KIROCREW_OS_HOME", pod_home)
        from kiro_crew.sandbox_moved_stores import _MOVED_STORE_VARS

        for _rel, name, _leaf, _is_file in _MOVED_STORE_VARS:  # pin the tier list alone
            monkeypatch.delenv(name, raising=False)
        profile = sandbox._build_seatbelt_profile(mode)

        prefix = '(deny file-write-unlink (subpath "'
        named = [line[len(prefix) : -3] for line in profile.splitlines() if line.startswith(prefix)]
        assert named
        # Shrink-only: a folder joins the exempt list only by editing this pin.
        assert set(sandbox._UNLINK_EXEMPT_DIRS) <= {".aws"}
        policy = sandbox._sandbox_policy()
        tier = {
            "standard": sandbox._STANDARD_DIRS,
            "cc": policy.cc_dirs(),
            "strict": policy.strict_dirs(),
        }[mode]
        held = [
            d
            for d in tier
            if d not in sandbox._UNLINK_EXEMPT_DIRS
            and not any(d == p or d.startswith(p + "/") for p in sandbox._CREW_HOME_PREFIXES)
            and d not in sandbox._DESKTOP_COOKIE_DIRS
        ]
        assert held
        expected = [os.path.join(_home(), rel) for rel in held]
        expected += [os.path.normpath(os.path.join(pod_home, rel)) for rel in held]
        assert sorted(named) == sorted(expected)

    def test_the_sso_cookie_store_is_masked_at_the_credential_tiers(self) -> None:
        """``.midway`` is a live bearer credential, the same class as ``.aws``."""
        assert ".midway" in sandbox._STRICT_DIRS
        assert ".midway" in sandbox._CC_DIRS
        assert ".midway" not in sandbox._STANDARD_DIRS

    def test_the_agent_runtime_auth_stores_stay_visible(self) -> None:
        """kiro-cli / amazon-q identity stores are fenced at the tool gate only.

        The agent runtime is itself spawned inside this sandbox and resolves its own
        access token from that store, so masking it would break the agent's model auth
        rather than protect anything. ``security.py`` states this explicitly.
        """
        for listing in (sandbox._STRICT_DIRS, sandbox._CC_DIRS, sandbox._STANDARD_DIRS):
            assert ".local/share/kiro-cli" not in listing
            assert ".local/share/amazon-q" not in listing


def _notes_backend_targets(mode: str = "standard") -> tuple[str, ...]:
    """What the adopted Notes backend's spawn gets back: its installed manifest's declaration."""
    return adopted_notes_lift(mode)


class TestAppBackendOwnedLeaves:
    """An app's OWN backend gets its state leaves back; nothing else changes.

    The Notes state is masked to fence agent subprocesses, but the Notes backend is
    itself a sandboxed spawn and is those files' only legitimate reader/writer. Its
    manifest declares the directory (``credentialMasks: ["state/"]``) and the spawn passes
    what that declaration lifts as ``extra_visible_dirs``; these tests pin that it lifts
    exactly that directory, on both platform builders, that a default build keeps the
    mask, and that core hands the backend nothing of its own any more.
    """

    #: The Notes backend owns one masked DIRECTORY, which holds all three state files.
    LEAVES = ("apps/md-notebook/data/state",)

    def test_core_hands_the_notes_backend_nothing_by_name(self) -> None:
        assert sandbox.app_backend_visible_targets("md-notebook") == ()

    def test_the_helper_resolves_both_home_spellings(self) -> None:
        targets = _notes_backend_targets()

        for prefix in _CREW_PREFIXES:
            for leaf in self.LEAVES:
                assert _crew_path(prefix, leaf) in targets

    def test_an_app_with_no_owned_leaves_gets_no_exemption(self) -> None:
        assert sandbox.app_backend_visible_targets("meetings") == ()
        assert sandbox.app_backend_visible_targets("no-such-app") == ()

    @_POSIX_ONLY
    def test_linux_unhides_the_owned_leaves_for_this_spawn(self) -> None:
        plan = sandbox._spawn_plan(
            sandbox_plan.BACKEND_NAMESPACE,
            "standard",
            extra_visible_dirs=_notes_backend_targets(),
        )
        hidden = set(plan.sensitive_dirs)

        for prefix in _CREW_PREFIXES:
            for leaf in self.LEAVES:
                assert _crew_path(prefix, leaf) not in hidden, f"{leaf} still masked"
            # The previous state directory stays masked for the backend as well.
            assert _crew_path(prefix, "md-notebook-staging") in hidden

    def test_macos_drops_every_rule_for_the_owned_leaves(self) -> None:
        profile = sandbox._build_seatbelt_profile(
            "standard", extra_visible_dirs=_notes_backend_targets()
        )

        for prefix in _CREW_PREFIXES:
            for leaf in self.LEAVES:
                target = _crew_path(prefix, leaf)
                # Read AND write, because the EPERM the issue reports is the write
                # side: the staged sibling temp is written fine and the rename onto
                # the masked literal is what Seatbelt refuses.
                assert f'"{target}"' not in profile, f"{leaf} still carries a deny rule"

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    @pytest.mark.parametrize("leaf", LEAVES)
    def test_a_default_build_keeps_the_mask(self, mode: str, prefix: str, leaf: str) -> None:
        """No exemption without the spawn asking: agent subprocesses stay fenced."""
        hidden, _readonly, files = _launcher_sets(mode)
        target = _crew_path(prefix, leaf)

        assert target in hidden
        assert target in files

    def test_the_backend_spawn_passes_the_owned_leaves(self) -> None:
        """`apps/backend.py` must thread the helper's result into ``wrap_argv``.

        Asserted structurally rather than by a full spawn, which needs a manifest, a
        reserved port, and a live interpreter: the call site must derive its visible
        set from the helper, keyed by the app being spawned — and only behind the
        immutable-provenance gate, so a third-party install that claimed the builtin's
        name cannot spawn with the builtin's credential leaves unmasked.
        """
        import inspect

        from kiro_crew.apps import backend as backend_mod

        src = inspect.getsource(backend_mod._start_app_backend_body)
        assert "app_backend_visible_targets(app_name)" in src
        assert "is_builtin_app(app_root=execution_path, app_name=app_name)" in src


class TestTheSealedAppRecordFolderStaysReadOnly:
    """The folder ``ctx.sealed_record`` writes keeps its READONLY disposition.

    The record lives in ``host-exec-grants``, which already carries the disposition (a
    keystone above, pre-created and no-follow), so nothing about the seal changes for
    it. Pinned here: the seam's folder IS that leaf, so a record moved to another folder
    has to bring a seal with it, and the carve-outs an app backend's own spawn passes
    (its declared leaves, under its data directory) do not lift the seal for that spawn.
    """

    LEAF = "host-exec-grants"
    #: What an app backend's spawn hands ``wrap_argv`` for a leaf its manifest declares.
    OWN = tuple(_crew_path(prefix, "apps/record-app/data/state") for prefix in _CREW_PREFIXES)

    def test_the_record_folder_is_the_sealed_keystone(self) -> None:
        from kiro_crew.apps import sealed_record_sdk

        assert sealed_record_sdk.GRANTS_LEAF == self.LEAF
        assert self.LEAF in TestKeystonesAreSealedInEveryMode.KEYSTONES
        assert self.LEAF in sandbox._CREW_READONLY_LEAVES
        assert self.LEAF in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES
        assert self.LEAF in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES

    @_POSIX_ONLY
    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    def test_linux_keeps_it_read_only_for_an_app_backends_spawn(self, prefix: str) -> None:
        plan = sandbox._spawn_plan(
            sandbox_plan.BACKEND_NAMESPACE, "standard", extra_visible_dirs=self.OWN
        )
        target = _crew_path(prefix, self.LEAF)

        assert target in set(plan.readonly), "the app backend could write its own record"
        assert target not in set(plan.sensitive_dirs)

    @pytest.mark.parametrize("prefix", _CREW_PREFIXES)
    def test_macos_keeps_denying_writes_for_an_app_backends_spawn(self, prefix: str) -> None:
        profile = sandbox._build_seatbelt_profile("standard", extra_visible_dirs=self.OWN)
        target = _crew_path(prefix, self.LEAF)

        assert f'(deny file-write* (subpath "{target}"))' in profile
        assert f'(deny file-link (subpath "{target}"))' in profile


class TestForeignMaskShadowGuard:
    """A carve-out spelling beneath a FOREIGN mask is refused, not carved.

    ``_hidden_path_contains_visible_path`` cancels any hidden mask entry that
    CONTAINS a visible path, so an ``extra_visible_dirs`` spelling planted beneath
    an independently masked directory (a data home relocated under a credential
    tree) would take that whole foreign mask down with it. Both crew-home carve-out
    producers — the policy-cache site in ``apps/backend.py`` and
    ``app_backend_visible_targets`` — must refuse such a spelling and keep the mask;
    their consumers fail closed on the masked path, which is strictly safer.
    """

    def test_a_path_beneath_a_masked_credential_tree_is_shadowed(self) -> None:
        # ``.gnupg`` is masked at EVERY tier, standard included, so a data home
        # planted beneath it shadows at the tier the app-backend spawn asks for.
        planted = os.path.join(_home(), ".gnupg", "crew", "policy_cache")
        assert sandbox.carveout_shadowed_by_foreign_mask(planted)

    def test_standard_mode_ignores_a_strict_only_mask(self) -> None:
        """``standard`` deliberately leaves ``~/.aws`` visible; there is no mask
        to take down, so an ungoverned standard-mode carve-out must be allowed
        (refusing would break md-notebook and cache-only backends for nothing)."""
        planted = os.path.join(_home(), ".aws", "crew", "policy_cache")
        assert not sandbox.carveout_shadowed_by_foreign_mask(planted, mode="standard")

    def test_strict_mode_refuses_beneath_a_strict_mask(self) -> None:
        planted = os.path.join(_home(), ".aws", "crew", "policy_cache")
        assert sandbox.carveout_shadowed_by_foreign_mask(planted, mode="strict")

    def test_cc_mode_refuses_beneath_a_cc_mask(self) -> None:
        planted = os.path.join(_home(), ".aws", "crew", "policy_cache")
        assert sandbox.carveout_shadowed_by_foreign_mask(planted, mode="cc")

    def test_a_sibling_prefix_is_not_an_ancestor(self) -> None:
        """``~/.gnupg-backup`` shares ``~/.gnupg``'s string prefix but is not
        beneath it — a ``startswith`` misimplementation reds here."""
        planted = os.path.join(_home(), ".gnupg-backup", "crew", "policy_cache")
        assert not sandbox.carveout_shadowed_by_foreign_mask(planted)

    def test_the_producer_threads_its_mode_to_the_guard(self, monkeypatch, tmp_path) -> None:
        """``app_backend_visible_targets(mode=...)`` must reach the guard: the
        same relocated spelling under a strict-only mask survives a standard
        spawn and is dropped from a strict one."""
        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".aws" / "relocated-crew"))
        reloc = str(tmp_path / ".aws" / "relocated-crew" / "apps/md-notebook/data/state")

        assert reloc in _notes_backend_targets()
        assert reloc not in _notes_backend_targets(mode="strict")

    def test_a_governance_floor_clamps_the_check_up(self, monkeypatch) -> None:
        """A ``sandbox.min_level`` floor raises the tier the masks are built for,
        so the shadow check must judge against the clamped tier, not the ask."""
        monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: "strict")
        planted = os.path.join(_home(), ".aws", "crew", "policy_cache")
        assert sandbox.carveout_shadowed_by_foreign_mask(planted, mode="standard")

    def test_a_masked_entry_itself_is_not_shadowed(self) -> None:
        """Equality is the carve-out's whole job; only a PROPER ancestor is foreign."""
        for target in (
            _crew_path(".kiro/crew", "workspace/md-notebook/pat"),
            # The default policy-cache spelling IS a masked entry (every tier list
            # carries ``.kiro/crew/policy_cache``); the cache-only carve-out must
            # keep working on a default layout.
            _crew_path(".kiro/crew", "policy_cache"),
        ):
            assert not sandbox.carveout_shadowed_by_foreign_mask(target), target

    def test_the_staging_roots_own_mask_entry_is_not_a_foreign_ancestor(
        self, monkeypatch, tmp_path
    ) -> None:
        """An ANCESTOR-LIFT producer asks about the mask entry it lifts.

        Its per-call directory is a proper DESCENDANT of that entry, so asking
        about the directory refuses on every layout, the default one included --
        which is exactly why the aws-control staging site asks about the root.
        Both are asserted, so the reason the site is shaped that way is pinned
        rather than only its verdict.
        """
        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "relocated-crew"))
        staging_root = str(tmp_path / "relocated-crew" / "aws-control-staging")

        assert staging_root in sandbox._relocated_crew_targets(("aws-control-staging",))
        assert not sandbox.carveout_shadowed_by_foreign_mask(staging_root)
        assert sandbox.carveout_shadowed_by_foreign_mask(
            os.path.join(staging_root, "drive-preview-abc")
        )

    def test_a_staging_root_beneath_a_masked_tree_is_shadowed(self, monkeypatch, tmp_path) -> None:
        """A data home relocated beneath ``~/.gnupg`` keeps that mask.

        The producer's own entry is exempt by the equality rule; the credential
        tree above it is not, and that is the layout the staging site must
        refuse rather than lift.
        """
        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".gnupg" / "relocated-crew"))
        staging_root = str(tmp_path / ".gnupg" / "relocated-crew" / "aws-control-staging")

        assert sandbox.carveout_shadowed_by_foreign_mask(staging_root)

    @pytest.mark.skipif(os.name != "posix", reason="the mask is a POSIX mechanism")
    def test_the_staging_site_refuses_to_spawn_under_a_foreign_mask(
        self, monkeypatch, tmp_path
    ) -> None:
        """The aws-control preview transfer fails closed instead of spawning.

        The third carve-out producer: on a data home relocated beneath
        ``~/.gnupg`` the staging carve-out would cancel that credential tree's
        mask for the CLI child, so the transfer must raise before ``_checked``
        runs -- and the per-call directory must still be cleaned up.
        """
        from kiro_crew.apps.builtins.aws_control.backend import storage

        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".gnupg" / "relocated-crew"))
        staging_root = tmp_path / ".gnupg" / "relocated-crew" / "aws-control-staging"
        staging_root.mkdir(parents=True)
        monkeypatch.setattr(storage, "_preview_staging_parent", lambda: staging_root)
        # Pinned, not inherited: an ``off`` tier skips the check by design, and a
        # governed host can clamp the tier either way.
        monkeypatch.setattr(storage, "effective_sandbox_mode", lambda _m: "standard")

        def _never_spawn(*args: object, **kwargs: object) -> str:
            raise AssertionError("the CLI must not be spawned under a foreign mask")

        monkeypatch.setattr(storage, "_checked", _never_spawn)

        with pytest.raises(ValueError, match="independently masked"):
            storage.get_object_head_bytes(
                "p",
                "us-east-1",
                "bucket",
                "drive",
                "key",
                account="111122223333",
                max_bytes=64,
            )

        assert not list(staging_root.iterdir()), "the per-call directory must be removed"

    @pytest.mark.skipif(os.name != "posix", reason="the mask is a POSIX mechanism")
    def test_a_host_with_no_mask_still_serves_the_preview(self, monkeypatch, tmp_path) -> None:
        """No mask can exist, nothing to unmask -- so no refusal either.

        An ``off`` tier makes ``wrap_argv`` ignore ``extra_visible_dirs``
        outright, and a non-POSIX host has no backend to apply one, so the grant
        lifts nothing and refusing on the same shadowed layout would cost a
        preview for no security gain. Driven through the tier arm because the
        platform arm would send the rest of the call down its other OS's
        branches. The shadowed layout is asserted through the guard first, so
        this cannot pass by the layout being safe.
        """
        from kiro_crew.apps.builtins.aws_control.backend import storage

        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".gnupg" / "relocated-crew"))
        staging_root = tmp_path / ".gnupg" / "relocated-crew" / "aws-control-staging"
        staging_root.mkdir(parents=True)
        assert sandbox.carveout_shadowed_by_foreign_mask(str(staging_root))

        monkeypatch.setattr(storage, "_preview_staging_parent", lambda: staging_root)
        monkeypatch.setattr(storage, "effective_sandbox_mode", lambda _m: "off")

        def _fake_checked(argv, profile, **kwargs):
            with open(argv[-1], "wb") as fh:
                fh.write(b"head")
            return json.dumps({"ContentRange": "bytes 0-3/4"})

        monkeypatch.setattr(storage, "_checked", _fake_checked)

        data, size = storage.get_object_head_bytes(
            "p",
            "us-east-1",
            "bucket",
            "drive",
            "key",
            account="111122223333",
            max_bytes=64,
        )

        assert (data, size) == (b"head", 4)

    @pytest.mark.skipif(os.name != "posix", reason="the mask is a POSIX mechanism")
    def test_a_transient_backend_probe_still_refuses(self, monkeypatch, tmp_path) -> None:
        """An uncached ``"none"`` must not be read as "no mask applies".

        ``detect_backend`` deliberately does NOT cache a transient probe failure,
        so a momentary fork or fd failure answers ``"none"`` once and the spawn's
        own re-probe answers with a backend. A check keyed on that answer would
        skip the refusal for a spawn that then applies the lift, which is the one
        direction this path must never fail in.
        """
        from kiro_crew.apps.builtins.aws_control.backend import storage

        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".gnupg" / "relocated-crew"))
        staging_root = tmp_path / ".gnupg" / "relocated-crew" / "aws-control-staging"
        staging_root.mkdir(parents=True)
        monkeypatch.setattr(storage, "_preview_staging_parent", lambda: staging_root)
        monkeypatch.setattr(storage, "effective_sandbox_mode", lambda _m: "standard")
        # The probe every backend question goes through, answering as it does on a
        # transient failure: uncached "none".
        monkeypatch.setattr(sandbox, "detect_backend", lambda **_kw: "none")
        monkeypatch.setattr(sandbox, "_backend", None)

        def _never_spawn(*args: object, **kwargs: object) -> str:
            raise AssertionError("a transient probe must not unmask the tree")

        monkeypatch.setattr(storage, "_checked", _never_spawn)

        with pytest.raises(ValueError, match="independently masked"):
            storage.get_object_head_bytes(
                "p",
                "us-east-1",
                "bucket",
                "drive",
                "key",
                account="111122223333",
                max_bytes=64,
            )

    def test_every_crew_home_carveout_producer_asks_the_guard(self) -> None:
        """The guard's worth is the SET of producers that call it.

        Five crew-home carve-out producers exist, and each asks the guard before
        handing a spelling to a spawn. A sixth that forgets is the defect this
        test catches. Structural, like the two sibling tests in this class, so
        deleting a call reds here instead of silently unmasking a tree.

        NOT a closed set over every ``extra_visible_dirs`` producer: three of the
        six in ``src/`` name a workspace or clone root. The Azure provider CLI
        spawn is a crew-home producer only in a pod, which is where it asks.
        """
        import inspect

        from kiro_crew.apps import backend as backend_mod
        from kiro_crew.apps.builtins.aws_control.backend import storage as storage_mod
        from kiro_crew.monitoring import provider_cli as provider_cli_mod

        for name, obj in (
            ("app_backend_visible_targets", sandbox.app_backend_visible_targets),
            ("app_declared_mask_targets", sandbox.app_declared_mask_targets),
            ("policy-cache spawn", backend_mod._start_app_backend_body),
            ("aws-control preview staging", storage_mod.get_object_head_bytes),
            ("pod Azure provider CLI spawn", provider_cli_mod.run_provider_cli),
        ):
            assert "carveout_shadowed_by_foreign_mask(" in inspect.getsource(obj), name

    def test_an_unmasked_location_is_not_shadowed(self) -> None:
        assert not sandbox.carveout_shadowed_by_foreign_mask(
            os.path.join(_home(), "projects", "notes")
        )

    def test_an_unresolvable_home_fails_toward_refusal(self, monkeypatch) -> None:
        """No mask universe to check means no carve-out, never a carve-anyway."""

        def _boom() -> object:
            raise RuntimeError("no home")

        monkeypatch.setattr(sandbox.Path, "home", staticmethod(_boom))
        assert sandbox.carveout_shadowed_by_foreign_mask("/anywhere/at/all")

    def test_the_md_notebook_carveout_drops_a_shadowed_spelling(
        self, monkeypatch, tmp_path
    ) -> None:
        """A data home relocated beneath a masked tree keeps that tree's mask.

        ``.gnupg`` is masked at the ``standard`` tier the app-backend spawn asks
        for. ``Path.home`` is pinned to ``tmp_path`` so the resolver (which
        CREATES the relocated directory) never writes beneath the real home.
        """
        monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".gnupg" / "relocated-crew"))

        # Positive first, so the absence loop below cannot pass vacuously: the
        # relocated spelling really is minted by the resolver and really does
        # trip the guard.
        leaf = "apps/md-notebook/data/state"
        shadowed_leaf = str(tmp_path / ".gnupg" / "relocated-crew" / leaf)
        assert shadowed_leaf in sandbox._relocated_crew_targets((leaf,))
        assert sandbox.carveout_shadowed_by_foreign_mask(shadowed_leaf)

        targets = _notes_backend_targets()

        shadowed_root = str(tmp_path / ".gnupg") + os.sep
        assert targets, "the default home spellings must survive the refusal"
        for target in targets:
            assert not target.startswith(shadowed_root), f"{target} would unmask ~/.gnupg"
        # The refusal is per-spelling: the default-home entries are still carved.
        assert os.path.join(str(tmp_path), f".kiro/crew/{leaf}") in targets

    def test_the_cache_site_guards_its_carveout(self) -> None:
        """`apps/backend.py` must thread the cache path through the shadow guard.

        Asserted structurally rather than by a full spawn (which needs a manifest, a
        reserved port, and a live interpreter), mirroring the sibling test above: the
        cache-only carve-out must consult the guard before widening ``_visible``.
        """
        import inspect

        from kiro_crew.apps import backend as backend_mod

        src = inspect.getsource(backend_mod._start_app_backend_body)
        assert "carveout_shadowed_by_foreign_mask(_cache_target)" in src


#: Both renderers, each planned against this host. A namespace plan reads the process's
#: uid and gid, which Windows does not have; the Seatbelt plan runs everywhere.
_BACKENDS = (
    pytest.param(sandbox_plan.BACKEND_NAMESPACE, marks=_POSIX_ONLY, id="namespace"),
    pytest.param(sandbox_plan.BACKEND_SEATBELT, id="seatbelt"),
)


class TestAPodChildsRemappedHomeIsMasked:
    """``acp.client._apply_pod_home_remap`` gives a pod's
    kiro-cli child a pod-owned ``HOME`` (``KIROCREW_OS_HOME``), where its grants
    land -- but every entry in the tier lists is ``$HOME``-relative joined against
    the GATEWAY's home, so none of them named the remapped tree.

    Both ACP transports freeze their sandbox BEFORE applying the remap, so a mask
    computed against the original home alone leaves the child's own ``$HOME`` resolving
    to an UNMASKED copy of the credential. Re-anchoring inside the planner (rather than
    feeding ``extra_hidden_dirs`` from each transport) makes the mask correct
    regardless of that call order, and covers both transports and both renderers from
    one place."""

    # The planner builds each target with ``os.path.normpath(os.path.join(os_home,
    # leaf))``, so an expected value spelled with a literal "/" matches only on POSIX --
    # on Windows the same call yields backslashes. Building the expected value through
    # the SAME two calls is platform-correct by construction, and keeps the assertion an
    # exact-membership check rather than a weaker substring test.
    _OS_HOME = "/pods/x/os-home"

    @staticmethod
    def _expected(leaf: str) -> str:
        return os.path.normpath(os.path.join(TestAPodChildsRemappedHomeIsMasked._OS_HOME, leaf))

    @staticmethod
    def _masked(backend: str, tier: str = "strict") -> list[str]:
        """Every tree this host's plan masks for *tier* on *backend*, repeats kept."""
        return [mask.path for mask in sandbox._spawn_plan(backend, tier).masks]

    @classmethod
    def _under_os_home(cls, backend: str) -> list[str]:
        root = os.path.normpath(cls._OS_HOME)
        return [
            path
            for path in cls._masked(backend)
            if path == root or path.startswith(root.rstrip(os.sep) + os.sep)
        ]

    @classmethod
    def _planned(cls, tier: str, listing: tuple[str, ...] | list[str]) -> list[str]:
        """The masks a pod's plan derives from *listing*, with the production pod leaves."""
        host = sandbox_plan.PlanHost(
            home=_home(),
            tier_dirs=tuple(listing),
            pod_os_home=cls._OS_HOME,
            pod_grant_store_leaves=frozenset(sandbox._POD_OS_HOME_GRANT_STORE_LEAVES),
            pod_masked_subleaves=tuple(sandbox._POD_OS_HOME_MASKED_SUBLEAVES),
        )
        request = sandbox_plan.SandboxRequest(tier=tier)
        return [mask.path for mask in sandbox_plan.plan_confinement(request, host).masks]

    @pytest.mark.parametrize("backend", _BACKENDS)
    def test_the_remapped_home_is_re_anchored_when_the_pod_marker_is_set(
        self, monkeypatch, backend: str
    ) -> None:
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv("KIROCREW_OS_HOME", self._OS_HOME)

        out = self._masked(backend)

        assert self._expected(".gnupg") in out
        # ``.aws`` is the pod's OWN grant store, carved out on purpose -- see
        # ``sandbox_plan.pod_home_targets``. The credential FILES under it stay masked.
        assert self._expected(".aws") not in out
        assert self._expected(".aws/config") in out
        assert self._expected(".aws/credentials") in out

    def test_every_listed_leaf_but_the_grant_store_is_re_anchored(self) -> None:
        out = self._planned("strict", (".aws", ".ssh"))

        assert self._expected(".ssh") in out
        assert self._expected(".aws") not in out
        assert self._expected(".aws/config") in out
        assert self._expected(".aws/credentials") in out

    def test_the_seeded_sso_token_directory_stays_reachable_in_tiers_that_mask_aws(
        self,
    ) -> None:
        """The pod's kiro-cli child WRITES its own MCP OAuth grants into
        `<os-home>/.aws/sso/cache`; `_seed_pod_os_home` creates it empty.

        Bind-masking `<os-home>/.aws` empty breaks that: the child's grant
        writes land in the overlay rather than the pod tree, so `mcp_grant`'s stat
        answers "no grant" forever. On Linux `is_kiro_cli` does not skip Crew's
        launcher (`delegate_to_kiro` is darwin/win32 only), so this mask really
        does reach the pod child. A read-only per-file re-expose cannot substitute:
        the child needs WRITE access, and the grant filenames are sha256 keys that
        do not exist at launcher-build time.

        `_STANDARD_DIRS` is deliberately EXCLUDED: standard mode leaves `.aws`
        visible so `credential_process` can reach Bedrock auth, so the carve-out is
        a no-op there and that tier's output is unchanged."""
        for tier, listing in (("strict", sandbox._STRICT_DIRS), ("cc", sandbox._CC_DIRS)):
            assert ".aws" in listing, "the tier list no longer masks .aws at all"
            out = self._planned(tier, listing)
            assert self._expected(".aws") not in out
            # Carving out the store must not reopen the file-credential leg.
            assert self._expected(".aws/config") in out
            assert self._expected(".aws/credentials") in out
            # A sibling credential leaf is still empty-masked.
            assert self._expected(".gnupg") in out
        # A tier that never masked .aws gains nothing, so standard-mode pods keep
        # byte-identical masks -- asserted rather than assumed.
        assert ".aws" not in sandbox._STANDARD_DIRS
        standard_out = self._planned("standard", sandbox._STANDARD_DIRS)
        assert self._expected(".aws/config") not in standard_out

    @pytest.mark.parametrize("backend", _BACKENDS)
    def test_a_non_pod_session_mask_is_unchanged(self, monkeypatch, backend: str) -> None:
        """Gated on the pod marker exactly as ``config.paths`` gates the resolver, so
        an ordinary session gains no rule."""
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.delenv("KIROCREW_OS_HOME", raising=False)
        ordinary = self._masked(backend)
        monkeypatch.setenv("KIROCREW_OS_HOME", self._OS_HOME)

        assert self._under_os_home(backend) == []
        assert self._masked(backend) == ordinary

    @pytest.mark.parametrize("backend", _BACKENDS)
    def test_the_marker_must_be_exactly_one(self, monkeypatch, backend: str) -> None:
        monkeypatch.setenv("KIROCREW_POD", "false")
        monkeypatch.setenv("KIROCREW_OS_HOME", self._OS_HOME)

        assert self._under_os_home(backend) == []

    @pytest.mark.parametrize("backend", _BACKENDS)
    def test_no_os_home_yields_nothing(self, monkeypatch, backend: str) -> None:
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.delenv("KIROCREW_OS_HOME", raising=False)
        ordinary = self._masked(backend)
        monkeypatch.setenv("KIROCREW_POD", "1")
        # A pod also masks the host data home's secrets; that rule has its own file
        # (``test_sandbox_pod_host_secret_mask``), so it is set aside here.
        host_secrets = set(sandbox._pod_host_crew_secret_targets())

        assert [m for m in self._masked(backend) if m not in host_secrets] == ordinary

    @pytest.mark.parametrize("backend", _BACKENDS)
    def test_a_remap_target_equal_to_the_real_home_adds_no_duplicate(
        self, monkeypatch, tmp_path, backend: str
    ) -> None:
        """Mirrors ``_relocated_crew_targets``: only paths that DIFFER from the
        ``$HOME``-relative spelling are added, so the mask list gains no repeat."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("KIROCREW_OS_HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        ordinary = self._masked(backend)
        monkeypatch.setenv("KIROCREW_POD", "1")
        # A pod also masks the host data home's secrets; that rule has its own file
        # (``test_sandbox_pod_host_secret_mask``), so it is set aside here.
        host_secrets = set(sandbox._pod_host_crew_secret_targets())

        assert [m for m in self._masked(backend) if m not in host_secrets] == ordinary

    @pytest.mark.parametrize("backend", _BACKENDS)
    def test_both_mask_builders_mask_the_remapped_home(
        self, monkeypatch, tmp_path, backend: str
    ) -> None:
        """One rule, both builders. The launcher (Linux) and the Seatbelt profile
        (macOS) each mask the tier list joined against ``home``, so a re-anchoring
        that reached only one backend's plan would be silently platform-specific.
        Read from the plan each builder renders, and from the profile itself."""
        pod = str(tmp_path / "pod")
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv("KIROCREW_OS_HOME", pod)

        masked = self._masked(backend)

        for leaf in (".gnupg", ".aws/config", ".aws/credentials"):
            assert os.path.normpath(os.path.join(pod, leaf)) in masked, leaf
        assert os.path.normpath(os.path.join(pod, ".aws")) not in masked
        if backend == sandbox_plan.BACKEND_SEATBELT:
            target = os.path.normpath(os.path.join(pod, ".aws", "config"))
            profile = sandbox._build_seatbelt_profile("strict")
            assert f'(deny file-read* (subpath "{target}"))' in profile


class TestTheModelsSealRefusesAWritableCarveout:
    """``models`` is READONLY, so no spawn may carve a writable window under it.

    The seal's whole point is that a sandboxed spawn needing a writable directory
    of its own cannot get one beneath this leaf -- a private window
    (``extra_private_dirs``) opens only inside a HIDDEN tree, and
    ``extra_writable_dirs`` may punch through the runtime parent's seal and
    nothing else. The local decision runtime is the caller that learned this: its
    work root moved to ``run/decisions/<id>`` (``local_runtime.WORK_SUBDIR``)
    because ``models/decisions/<id>`` met ``EROFS`` under this seal. These two
    cases pin both halves of that answer, so a future move back is caught here
    rather than by a model that silently stops activating.
    """

    def _relocated_home(self, monkeypatch, tmp_path):
        home = tmp_path / "crew-home"
        home.mkdir()
        monkeypatch.setattr(sandbox, "config_dir", lambda: home)
        return home

    @staticmethod
    def _carved(profile: str, path) -> bool:
        lexical = os.path.normpath(str(path))
        spellings = dict.fromkeys((lexical, os.path.realpath(lexical)))
        return all(f'(allow file-write* (subpath "{s}"))' in profile for s in spellings)

    def test_the_decision_work_dir_under_run_is_approved(self, monkeypatch, tmp_path) -> None:
        home = self._relocated_home(monkeypatch, tmp_path)
        own = home / "run" / "decisions" / "laya"
        own.mkdir(parents=True)

        profile = sandbox._build_seatbelt_profile("strict", extra_writable_dirs=(str(own),))

        assert self._carved(profile, own)

    def test_the_same_dir_under_the_models_seal_is_refused(self, monkeypatch, tmp_path) -> None:
        home = self._relocated_home(monkeypatch, tmp_path)
        under_models = home / "models" / "decisions" / "laya"
        under_models.mkdir(parents=True)

        profile = sandbox._build_seatbelt_profile(
            "strict", extra_writable_dirs=(str(under_models),)
        )

        assert not self._carved(profile, under_models)
        # Nothing else gained a window either: the validator skips the candidate
        # rather than degrading it to a narrower carve-out.
        assert "(allow file-write*" not in profile

    @_POSIX_ONLY
    @pytest.mark.parametrize(
        ("leaf", "approved"),
        [(os.path.join("run", "decisions"), True), (os.path.join("models", "decisions"), False)],
    )
    def test_the_linux_launcher_agrees_with_seatbelt(
        self, monkeypatch, tmp_path, leaf: str, approved: bool
    ) -> None:
        home = self._relocated_home(monkeypatch, tmp_path)
        own = home / leaf / "laya"
        own.mkdir(parents=True)

        plan = sandbox._spawn_plan(
            sandbox_plan.BACKEND_NAMESPACE, "strict", extra_writable_dirs=(str(own),)
        )

        assert (os.path.normpath(str(own)) in plan.writable) is approved


class TestTheBotMoveLedgerIsSealedInEveryMode:
    """The Bot-move ledger the gateway's approval gates read a moved Bot's held limits
    from is read-only for every sandboxed child, its parent rename-guarded."""

    @staticmethod
    def _ledger() -> str:
        from kiro_crew import mate_config_migration

        return os.path.normpath(str(mate_config_migration._ledger_path()))

    @staticmethod
    def _revoked() -> str:
        from kiro_crew import mate_approval_revocations

        return os.path.normpath(str(mate_approval_revocations._path()))

    def _journal(self) -> str:
        return os.path.join(os.path.dirname(self._revoked()), "revoked-approvals.next.json")

    def test_the_resolver_names_the_ledger_the_gate_reads(self) -> None:
        assert sandbox._resolved_mate_ledger_targets() == [
            self._ledger(),
            self._revoked(),
            self._journal(),
        ]

    @_POSIX_ONLY
    def test_a_linked_kiro_home_seals_the_resolved_ledger_too(self, tmp_path, monkeypatch):
        """Seatbelt matches the resolved path, so a write through a linked ``~/.kiro``
        meets no rule naming only the lexical spelling."""
        from kiro_crew.config import paths

        real = tmp_path / "real-kiro"
        (real / "mates").mkdir(parents=True)
        (real / "mates" / "revoked-approvals.json").write_text("{}\n", encoding="utf-8")
        (real / "mates" / "revoked-approvals.next.json").write_text("{}\n", encoding="utf-8")
        (real / "mates" / "migrated.json").write_text("{}\n", encoding="utf-8")
        link = tmp_path / "kiro-link"
        link.symlink_to(real, target_is_directory=True)
        monkeypatch.setattr(paths, "_mate_agents_dir_override", lambda: link / "mates" / "agents")
        lexical = str(link / "mates" / "migrated.json")
        resolved = str(real / "mates" / "migrated.json")
        assert self._ledger() == lexical

        resolved_journal = str(real / "mates" / "revoked-approvals.next.json")
        resolved_revoked = str(real / "mates" / "revoked-approvals.json")
        assert sandbox._resolved_mate_ledger_targets() == [
            lexical,
            resolved,
            str(link / "mates" / "revoked-approvals.json"),
            resolved_revoked,
            str(link / "mates" / "revoked-approvals.next.json"),
            resolved_journal,
        ]
        profile = sandbox._build_seatbelt_profile("strict")
        assert f'(deny file-write* (literal "{resolved}"))' in profile
        assert f'(deny file-write* (literal "{resolved_revoked}"))' in profile
        assert f'(deny file-write* (literal "{resolved_journal}"))' in profile

    @_POSIX_ONLY
    @pytest.mark.parametrize("mode", _MODES)
    def test_linux_seals_the_ledger_read_only(self, mode: str) -> None:
        hidden, readonly, files = _launcher_sets(mode)
        ledger = self._ledger()

        assert ledger in readonly, f"the ledger is writable through the {mode} sandbox"
        assert ledger not in hidden and ledger not in files, "the ledger must stay readable"

    @pytest.mark.parametrize("mode", _MODES)
    def test_macos_denies_writes_to_the_ledger(self, mode: str) -> None:
        profile = sandbox._build_seatbelt_profile(mode)
        ledger = self._ledger()

        assert f'(deny file-write* (literal "{ledger}"))' in profile
        assert f'(deny file-write* (subpath "{ledger}"))' in profile
        assert f'(deny file-read* (subpath "{ledger}"))' not in profile

    @_POSIX_ONLY
    @pytest.mark.parametrize(
        "backend", (sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT)
    )
    def test_the_ledger_parent_cannot_be_renamed(self, backend: str) -> None:
        mates = os.path.dirname(self._ledger())
        os.makedirs(mates, exist_ok=True)
        host = sandbox._live_plan_host(
            sandbox_plan.SandboxRequest(tier="standard", backend=backend)
        )

        assert mates in host.readonly_ancestor_guards

    @_POSIX_ONLY
    def test_an_absent_ledger_is_created_empty_so_the_seal_has_a_file(self) -> None:
        """A bind needs a file, and the first Bot move can come after a sandbox started."""
        from kiro_crew import mate_config_migration, mate_held_rules

        ledger = self._ledger()
        assert not os.path.lexists(ledger)

        assert sandbox._materialize_mate_ledger() == [ledger, self._revoked(), self._journal()]
        with open(ledger, "rb") as fh:
            assert fh.read() == b"{}\n"
        assert os.stat(ledger).st_mode & 0o777 == 0o600
        assert mate_config_migration._read_ledger() == {}
        assert mate_held_rules._held_entries() == {}
        assert mate_config_migration.moved_from_agents() == frozenset()
        spec = {"allowedTools": ["shell"]}
        assert mate_held_rules.strip_held_approvals(spec, "m-1", "ada") == {
            "allowedTools": ["shell"]
        }

        recorded = b'{\n  "migrated": ["ada"]\n}\n'
        with open(ledger, "wb") as fh:
            fh.write(recorded)
        assert sandbox._materialize_mate_ledger() == []
        with open(ledger, "rb") as fh:
            assert fh.read() == recorded
