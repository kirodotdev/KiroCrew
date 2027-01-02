"""The crew-home leaves the launcher may create or pin before it seals them.

``mount(2)`` cannot target an absent path, so a seal of an absent ceiling or mask target
is skipped unless the leaf is materialised first; these tables say which leaves may be
created (and with what empty content) and which are pinned without following a link.
:func:`_move_into_place` is how a created file gets its name.
One of the owners ``kiro_crew.sandbox`` is carved into: every name here stays readable
and patchable as ``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import contextlib
import os

from kiro_crew import platform_compat
from kiro_crew.sandbox_leaves import (
    _AUTH_STORE_STAGING_LEAF,
    _LIVE_TARGET_STAGING_LEAF,
    _MD_NOTEBOOK_RETIRED_STATE_LEAVES,
    _MD_NOTEBOOK_STAGING_LEAF,
    _MD_NOTEBOOK_STATE_LEAVES,
    _SECRET_REQUEST_POLICY_LEAF,
    _UPDATE_STAGING_LEAF,
    MD_NOTEBOOK_APP_NAME,
)

#: The subset of ``_CREW_READONLY_LEAVES`` the launcher may CREATE in order to seal.
#:
#: ``mount(2)`` cannot target a path that does not exist, so the READONLY seal below
#: skips an absent ceiling and leaves the data home writable at that name — which is
#: the whole hole on a default install, where none of these has been written yet.
#: Materialising the path first closes it, and that is only sound for a leaf that
#: clears BOTH of the following.
#:
#: 1. An EMPTY document must mean what an ABSENT file means to the reader:
#:
#:    * ``profiles`` — an empty dir yields no profile, same as no dir;
#:    * ``memory_stores`` — an empty root declares or provisions no store. The
#:      gateway can later create named stores inside the directory bind; no
#:      database, member configuration or Global V1 path is created here;
#:    * ``browser-harness`` — an empty dir means the engine is not installed,
#:      exactly as a missing dir does; its directory bind shows a later gateway
#:      install while withholding every agent-side write;
#:    * ``computer-use`` — an empty dir means no desktop check has run, exactly as
#:      a missing dir does;
#:    * ``computer_use.json`` — ``computer_use.enable_state.load_state`` reads ``{}``
#:      as DISABLED, which is what an absent keystone means;
#:    * ``oauth_endpoints.json`` — ``security._validate_operator_oauth_entries``
#:      extends trust by nothing for ``{}``;
#:    * ``aws_service_consent.json`` — ``aws_consent._read_all`` returns ``{}`` for
#:      both absent and empty, so every service stays unconfirmed;
#:    * ``denied_commands.json`` — ``hooks.load_denied_commands_state`` returns ``{}``
#:      for both, so no built-in rule is turned on and only the floors and pins
#:      apply, the shipped default (criterion 2 is argued at its entry);
#:    * ``decisions_consent.json`` — ``decisions.consent.load_state`` reads ``{}``
#:      as NOT CONSENTED, which is what an absent keystone means;
#:    * ``memory_provider_consent.json`` — ``memory_provider.consent.read_grants``
#:      reads ``{}`` as no grant, so every remote provider still asks for consent;
#:    * ``duplex_voice_choice.json`` — ``voice_choice.read`` reads ``{}`` as no
#:      provider picked, so nobody else hears the microphone;
#:    * ``memory_provider_migrations`` — an empty directory holds no move job, so
#:      there is nothing to resume or roll back;
#:    * ``memory_cloud_sync`` — an empty directory holds no sync state, so the next
#:      pass pairs what the store and the account both hold and deletes nothing;
#:    * ``memory_provider_bench`` — an empty directory holds no run or eval set, so
#:      there is nothing to resume or clean up;
#:    * ``shared_crew_preview.json`` — ``shared_crew.preview.read_stored`` reads
#:      ``{}`` as OFF, which is what an absent keystone means;
#:    * ``settings_seeds.json`` — ``acp.seed_provenance._load`` finds no ``seeds``
#:      mapping in ``{}`` and returns having recorded nothing, so every settings
#:      path reads as unowned. Identical to absent, and the leaf that most needs
#:      materialising: it is written only once a claude-agent-acp session has
#:      actually seeded a work dir, so on every install that has not it is exactly
#:      the absent-and-therefore-writable name this list exists to close.
#:
#: 2. A STALE read of that empty document must fail toward refusal. The seal is a
#:    bind mount of the pre-created inode, so until a host save changes what the name
#:    holds a sandboxed reader sees the empty document: "disabled" / "no consent" /
#:    "no extra endpoints" for the JSON files above — narrower than the truth — and
#:    for ``settings_seeds.json`` "Crew owns no settings file", so the writer takes
#:    its leave-it-alone branch: the seed is not refreshed, and nothing is overwritten
#:    or unlinked. A writer that rewrites in place (``atomic_write.rewrite_in_place``:
#:    ``decisions_consent.json``, ``shared_crew_preview.json``,
#:    ``credential_redaction.json``, ``mcp_body_fields.json``,
#:    ``ssh_auth_sock_consent.json``) keeps the inode, so its reader then sees the
#:    owner's record under the seal; one that publishes by rename detaches the seal
#:    in a running sandbox until it respawns (the ``config.json`` residual in
#:    ``security.md``). The empty ``profiles`` dir is exempt from the concern
#:    entirely: a directory bind shows live contents, so a profile added later is
#:    visible.
#:
#: ``security_policy.json`` is the one file here whose document is not ``{}``: its loader
#: refuses ``{}``, so it gets the placeholder every reader takes as no file
#: (:func:`_ceiling_document`).
#:
#: DELIBERATELY EXCLUDED, and ``test_sandbox_absent_ceiling_seal`` holds this to the only
#: read-only file leaves a spawn may leave absent:
#:
#:   * ``admission_policy.json`` — already seeded at first run by
#:     ``platform.admission.seed_default_policy``, so it is not absent to begin with;
#:   * ``crons.json`` — the cron store's retired location. The same pass records the new
#:     layout (``cron_service.store_location.settle_layout``) or refuses the spawn, and a
#:     file that appears at the old name after that is set aside, never read as the store.
#:
#: The same ``mount(2)`` limit leaves the ``sensitive_dirs`` / ``sensitive_files``
#: mask loops skipping their own absent targets. That is a real sibling gap, not one
#: this list closes: a mask needs the opposite treatment (an empty bind OVER the
#: name), and ``_CREW_HIDDEN_LEAVES`` has no reader to prove an empty document is
#: absent-equivalent, so each leaf needs its own argument.
_CREW_PRECREATE_READONLY_DIR_LEAVES: tuple[str, ...] = (
    # The app-agent launch directory. Absent, the seal is skipped and a sandbox could
    # create it and plant the spec a launch copy's kiro-cli would read; its only
    # writer (``launch_process_cwd``) accepts the existing empty 0700 directory.
    "app-agent-launch",
    "app-adoption",
    # Empty roots confer no run authority; directory mounts expose later
    # gateway records without letting a sandbox create the missing root.
    "subagents",
    "member-memory-bindings",
    # Absent, a sandbox could create the directory and write the identity records the
    # gateway's session check reads.
    "session-tokens",
    "memory_stores",
    # Memory move jobs and ledgers: absent, a sandbox could create the directory and
    # seed a ledger that a rollback would then delete from.
    "memory_provider_migrations",
    # Memory cloud sync state: absent, a sandbox could create the directory and seed
    # a state whose pairings the next pass would delete by.
    "memory_cloud_sync",
    # Benchmark runs and ledgers: absent, a sandbox could create the directory and seed
    # a ledger whose stores a cleanup would then reset.
    "memory_provider_bench",
    "profiles",
    # The crew webview template directory. A fence only fences an EXISTING path:
    # the Linux launcher skips the read-only mount for an absent target, so on a
    # fresh install -- where no operator has dropped an override yet -- the
    # directory does not exist, the seal is silently skipped, and the agent can
    # create it and author its own template. Which is precisely the write the
    # read-only listing above exists to deny, so without this entry that listing
    # protects only hosts that happen to have the directory already.
    "panel-templates",
    # The Browser Harness prefix: until the owner presses Install in Settings the
    # directory is absent, the seal is skipped, and the name is one an agent could
    # create and fill with an interpreter the gateway later executes. An empty
    # directory reads as "not installed" to ``browser_harness.install.install_state``
    # exactly as an absent one does.
    "browser-harness",
    # The optional channel SDK root, for the ``browser-harness`` reason: absent until
    # the owner presses Install, and an absent target is a name the agent may create
    # and fill with code the gateway later imports. Empty reads as "not installed".
    "extras",
    # The Computer Use leaf, for the ``browser-harness`` reason: absent until the first
    # desktop check, and an empty directory reads as "no check has run"
    # (``computer_use.check_record.read_entries``), exactly as an absent one does.
    "computer-use",
    # The KAS engine bundle root, for the ``browser-harness`` reason: on an install
    # that has never run ``kirocrew kas install`` the directory is absent, and an
    # absent target is a seal skipped and a name the agent may create.
    "engines",
    # The decision log, on the ``profiles`` argument rather than the JSON one.
    # (1) An EMPTY dir means what an ABSENT dir means to its only reader:
    # A reader resolves a day-file by name and skips one that is not there, so no
    # day-files is no rows either way. (2) A stale read cannot arise, because a
    # directory bind shows LIVE contents -- a day-file the gateway writes later is
    # seen, not frozen out. Without this entry the seal skips the absent directory,
    # which is the state of every install that has never sampled a decision, and
    # leaves exactly the name an agent would create in order to forge a verdict.
    "decisions",
    # Downloaded model weights, on the same argument. (1) Every reader resolves a
    # weight or decoder FILE by name and treats a missing file as not installed, so
    # an empty directory reads as no model, exactly as an absent one does. (2) The
    # directory bind is live, so a file the gateway downloads later is seen. Without
    # this entry the seal skips the directory on every install that has not finished
    # its first download, which is the window a sandboxed shell would use to swap
    # the bytes the loaders verify.
    "models",
    # The own-``kirocrew`` link directory, on the same argument: an empty directory
    # is a PATH entry with nothing in it, exactly as an absent one, and the bind is
    # live, so the link the gateway writes at start is seen. Without this entry the
    # seal skips the directory until that first write, and a sandboxed shell could
    # create it and plant the ``kirocrew`` every later PATH lookup finds first.
    "kirocrew-bin",
    # The cron store directory. An empty directory reads as a store with no jobs,
    # exactly as an absent one, and the bind is live, so every save the gateway
    # makes is seen. Without pre-creation a sandbox could create the name and put
    # a job in it before the gateway's first save.
    "cron-store",
    # The redaction allow-list, on the same argument: no file means no host
    # allowed, which is what an empty directory means too, and the bind is live.
    "redaction-allow",
    # Host-exec authorization grants (``apps/host_exec_grants.py``). Absent until the
    # first host-exec app is enabled, so without pre-creation the read-only seal is
    # skipped on every install that has not enabled one -- and a sandboxed shell could
    # then create the directory and plant its own grant marker, which the pod gate
    # reads as authorization to run code outside the sandbox. An empty directory reads
    # as "no app granted", exactly as an absent one does, and the bind is live so a
    # grant the gateway writes later is seen. Pre-created here as a mount point so it
    # cannot be renamed around either.
    "host-exec-grants",
    # Worktree leftover receipts (``dashboard/handlers/worktree_leftovers``): absent
    # until a create fails with a held file, so without pre-creation a sandboxed
    # shell could create the directory and plant a receipt the next create reads
    # as authorization to delete the directory at the derived path. An empty
    # directory reads as "no leftover", exactly as an absent one does.
    "worktree-leftovers",
    # Pi's gate launcher and sealed extension. Materialised here rather than only by
    # the adapter so the directory is a read-only mountpoint before ANY sandbox starts,
    # including the first pi spawn on a fresh install.
    "pi-gate",
    # KAS MCP launch snapshots: the launcher reads a snapshot by name and refuses a
    # missing one, so an empty directory means what an absent one does, and the
    # bind is live, so a snapshot the gateway writes later is seen.
    "kas-mcp-launch",
    # Connection bridge snapshots, for the same reasons.
    "crew-oauth-bridge",
    # The AWS hand-out helper: an empty directory means no helper, which a session
    # reads as "no hand-out", and the bind is live, so the helper the gateway writes
    # at the first wired spawn is seen.
    "aws-handout",
    # Empty directories are absent-equivalent to the approval and resolution readers.
    # Pre-creation gives Linux concrete bind targets on a fresh install.
    "mcp-launch-approvals",
    "mcp/resolved",
    # The per-template MCP additions record, on the same argument: an absent record
    # reads as no additions, so an empty directory is the same answer, and the bind
    # is live, so the gateway's first write is seen. Without this entry the seal
    # skips the directory until that write, which is the window a sandboxed shell
    # would use to plant a record the next rebuild merges.
    "template-mcp-additions",
    # The skill projection's side files, on the ``profiles`` argument. (1) Every reader
    # resolves a record, a lease or the ledger by name under it and treats a missing
    # one as absent, so an empty directory is no record, no lease and no ledger,
    # exactly as an absent one. (2) The bind is live, so the records the gateway
    # writes on the first spawn are seen. Without this entry the seal skips the
    # directory on every install until that first spawn, which is the window a
    # sandboxed shell would use to plant the record a later resume resolves through.
    "skill-projection",
    # The settings-seed provenance directory, on the ``profiles`` argument. (1) Its
    # reader (``acp.seed_provenance._read_disk_seeds``) reads a missing sidecar file
    # as no records, exactly as it reads an absent directory. (2) The bind is live,
    # so every later seed write is seen.
    # Without this entry the seal skips the directory until the first seed, and the
    # name is one an agent could create to forge the record.
    "seed-provenance",
    # The gateway's config publication record (``config.write_provenance``), on the
    # ``profiles`` argument. (1) Its reader, the launcher's pin, reads a missing record
    # as vouching for nothing, exactly as it reads an absent directory: the refusal the
    # pin always made. (2) The bind is live, so every later config save's record is seen.
    # Without this entry the name is one an agent could create to forge the record that
    # lets a changed config.json pass the pin.
    "config-provenance",
    # The app checkout root. An empty directory is "no app installed", exactly as an
    # absent one, and the bind is live, so a checkout the installer adds later is seen.
    # Without this entry the seal skips the directory on every install that has not
    # installed an app yet, and a sandboxed shell could create it and plant a checkout.
    "app-sources",
    # The channel host's state. Every reader finds a file by name, so an empty directory
    # is "no server ran yet", exactly as an absent one, and the bind is live, so the
    # key files and state a later host start writes are seen. Without this entry a
    # sandboxed shell could create it before the preview's first start and plant state.
    "channel-host",
    # The deployed-hosts record. Its reader treats an absent file as "no host deployed",
    # so an empty directory reads the same; without this entry a sandboxed shell could
    # create the directory before the first deploy and plant a host.
    "deployed-hosts",
)
#: Read-only directory leaves whose NAME must remain the mounted name. A resolving
#: symlink is unsafe here: the mount follows its target and leaves the lexical name
#: replaceable, which would let an agent choose the executable the gateway runs --
#: or, for ``decisions``, keep writing the log the owner reads verdicts from after
#: its target was sealed instead of the leaf. Every seal here is the load-bearing
#: half of a control, so none may be satisfied by a link the governed party planted.
_CREW_NOFOLLOW_READONLY_DIR_LEAVES: tuple[str, ...] = (
    "app-agent-launch",
    "app-adoption",
    "browser-harness",
    "extras",
    "computer-use",
    "engines",
    "subagents",
    "member-memory-bindings",
    "session-tokens",
    "decisions",
    "models",
    "kirocrew-bin",
    "redaction-allow",
    "cron-store",
    "host-exec-grants",
    "worktree-leftovers",
    "pi-gate",
    "kas-mcp-launch",
    "crew-oauth-bridge",
    "aws-handout",
    "mcp-launch-approvals",
    "mcp/resolved",
    "template-mcp-additions",
    "skill-projection",
    "seed-provenance",
    "config-provenance",
    "app-sources",
    "channel-host",
    "deployed-hosts",
)
assert set(_CREW_NOFOLLOW_READONLY_DIR_LEAVES) <= set(_CREW_PRECREATE_READONLY_DIR_LEAVES)
#: Read-only FILE leaves whose NAME must remain the sealed name, for the same reason
#: as the directory list above and needing its own entry because the file loop in
#: ``sandbox_seals._materialize_sealable_ceilings``
#: only WARNS on an alias where the directory loop REFUSES. A bind mount seals the
#: link's REFERENT, so a leaf that resolves leaves the lexical name replaceable in a
#: writable parent: a sandboxed process unlinks it and drops its own file there, and
#: the seal is intact around a name that now means something else. For ``cloud.json``
#: that name decides which container image a Fargate launch runs, and the task's
#: execution role delivers the model credential into it.
_CREW_NOFOLLOW_READONLY_FILE_LEAVES: tuple[str, ...] = ("cloud.json",)

#: Every strict no-alias crew-home leaf a DELEGATED spawn's workspace must not overlap, with
#: the wording that names which seal an operator is looking at. The refusal's target list is
#: DERIVED from these keys rather than from one of the two lists above, because a list-shaped
#: derivation covers one SHAPE and leaves the other uncovered with nothing saying so: a leaf
#: sealed as a DIRECTORY is not reached by a derivation over the FILE leaves, and a workspace
#: set to it keeps the write its seal denies. The assert below makes drift loud in both
#: directions -- a sealed leaf with no wording, and wording for a leaf nothing seals.
_DELEGATED_OVERLAP_LEAF_REASONS: "dict[str, tuple[str, str]]" = {
    "cloud.json": (
        "sealed cloud configuration",
        "the agent could choose the container image a Fargate launch runs, and the task's "
        "execution role delivers the model credential into it",
    ),
    "browser-harness": (
        "sealed browser engine",
        "the agent could replace the Browser Harness interpreter or the Chromium the "
        "gateway runs against the user's own browser",
    ),
    "extras": (
        "sealed channel SDKs",
        "the agent could replace the channel SDK code the gateway imports",
    ),
    "computer-use": (
        "sealed desktop check",
        "the agent could write a desktop check record that says a check passed when none ran",
    ),
    "engines": (
        "sealed agent engine",
        "the agent could replace the KAS engine code and Node runtime every later session runs",
    ),
    # These two are gateway-owned run records: results stay readable, and agent code must
    # not rewrite the app owner a continuation restores its authorization from. The wording
    # follows _CREW_READONLY_LEAVES' own note on them. Every leaf sealed on either nofollow
    # list needs an entry here, which is what the assert below enforces.
    "subagents": (
        "sealed run records",
        "the agent could rewrite the app owner a cold continuation restores its "
        "authorization from",
    ),
    "member-memory-bindings": (
        "sealed run records",
        "the agent could rewrite the app owner a retained V1 run restores its "
        "authorization from",
    ),
    "session-tokens": (
        "sealed session identity records",
        "the agent could write a record that makes a session key attested",
    ),
    # Sealing the seam that turns the feature on without sealing the record it writes
    # would be half a control: appending one feedback row is enough to put a verdict
    # in the owner's own summary. Every legitimate writer is the gateway, outside the
    # sandbox.
    "decisions": (
        "sealed decision log",
        "the agent could append a feedback row the owner's summary counts as a "
        "verdict nobody gave",
    ),
    "models": (
        "sealed model weights",
        "the agent could swap the weights a digest-pinned loader verifies before it "
        "reopens them by name",
    ),
    "kirocrew-bin": (
        "sealed kirocrew link",
        "the agent could choose the kirocrew every later PATH lookup runs",
    ),
    "cron-store": (
        "sealed cron store",
        "the agent could schedule work of its own choosing, with its own approval mode",
    ),
    "redaction-allow": (
        "sealed redaction allow-list",
        "the agent could allow the host it wants to send conversation data to",
    ),
    "host-exec-grants": (
        "sealed host-exec grant directory",
        "the agent could plant a grant that authorizes running a pod's code outside "
        "the sandbox without an owner enable",
    ),
    "worktree-leftovers": (
        "sealed worktree leftover receipts",
        "the agent could plant a receipt that authorizes deleting a folder at a "
        "worktree path the route never made",
    ),
    "pi-gate": (
        "sealed pi gate runtime",
        "the agent could plant the launcher a later pi session execs out of",
    ),
    "kas-mcp-launch": (
        "sealed KAS MCP launch snapshots",
        "the agent could choose the command and environment a later MCP server start runs",
    ),
    "crew-oauth-bridge": (
        "sealed Connection bridge snapshots",
        "the agent could choose the bridge token and port a later Connection bridge uses",
    ),
    "aws-handout": (
        "sealed AWS hand-out helper",
        "the agent could replace the helper every chat's aws command runs with that "
        "chat's hand-out bearer",
    ),
    "mcp-launch-approvals": (
        "sealed MCP launch approvals",
        "the agent could approve a command the gateway launches outside the sandbox",
    ),
    "mcp/resolved": (
        "sealed resolved MCP launches",
        "the agent could replace the executable the gateway substitutes for an approved launch",
    ),
    "template-mcp-additions": (
        "sealed template MCP additions",
        "the agent could record a server of its choosing that the next rebuild mounts",
    ),
    "skill-projection": (
        "sealed skill-view records",
        "the agent could forge the record that maps a stored skill-view name to the agent "
        "a later resume runs as",
    ),
    "seed-provenance": (
        "sealed settings-seed record",
        "the agent could forge the record that lets Kiro Crew overwrite and delete a "
        "settings.local.json the user wrote",
    ),
    "config-provenance": (
        "sealed config publication record",
        "the agent could forge the record that lets a substituted config.json pass the "
        "launcher's identity check",
    ),
    "app-adoption": (
        "sealed adoption ledgers",
        "the agent could forge a ledger that makes the gateway adopt and trust an app again",
    ),
    "app-agent-launch": (
        "sealed app-agent launch directory",
        "the agent could plant the agent spec kiro-cli runs for an app's own agent",
    ),
    "app-sources": (
        "sealed app source checkouts",
        "the agent could rewrite the code an installed app runs on its next start",
    ),
    "channel-host": (
        "sealed channel host state",
        "the agent could plant a message a channel server delivers to a bot's chat",
    ),
    "deployed-hosts": (
        "sealed deployed-hosts record",
        "the agent could add a foreign host and have a webapp card frame that site",
    ),
}
assert set(_DELEGATED_OVERLAP_LEAF_REASONS) == set(_CREW_NOFOLLOW_READONLY_FILE_LEAVES) | set(
    _CREW_NOFOLLOW_READONLY_DIR_LEAVES
)

_CREW_PRECREATE_READONLY_FILE_LEAVES: tuple[str, ...] = (
    # The security policy, absent until an operator writes one. Its document is the
    # placeholder, which every reader takes as no file (criterion 1). Criterion 2 is moot:
    # an operator who edits the file keeps its inode, so a sandboxed reader sees the edit,
    # and one who replaces it detaches the seal (the ``config.json`` residual below).
    "security_policy.json",
    # The app admission policy: ``{}`` is ``AppAdmissionPolicy.open_default()`` field for
    # field, which is what an absent file means (criterion 1). Its readers run in the
    # gateway and the operator's CLI, outside the sandbox (criterion 2).
    "app_admission.json",
    # The dev-mode grant record. ``dev_mode._read_dev_grants`` reads ``{}`` as no grants,
    # and the gateway writes the same ``{}`` at its start (criterion 1). A reader frozen at
    # it sees fewer grants than there are (criterion 2). The one nested entry: its folder
    # is made first (:func:`_make_nested_ceiling_parent`).
    "apps/.dev-grants.json",
    # The launch record. Criterion 1 (an EMPTY document means what an ABSENT one means) is
    # met by ``LaunchState.load`` treating a document carrying none of its three keys as no
    # record at all and consulting the legacy fields, which is exactly what it does for an
    # absent file -- so a pre-created ``{}`` cannot strand an install whose pointer still
    # lives in ``cloud.json``. Criterion 2 (a stale sealed read fails toward refusal) holds
    # too: a sandboxed reader frozen at ``{}`` sees no tag and the command exits with "no
    # previous launch found" rather than acting on one, which is narrower than the truth.
    "cloud_launch_state.json",
    # The microvm crew records, pre-created for the reason this list exists: the file does
    # not appear until the lane's first launch, and ``mount(2)`` cannot seal a name nothing
    # occupies -- so without this the leaf stays WRITABLE in-sandbox on every install that
    # has not launched a microvm crew yet, which is most of them.
    #
    # Criterion 1 (an EMPTY document means what an ABSENT one means) holds on BOTH of
    # this store's readers, which is what the criterion asks and what the tolerant read
    # alone does not establish: ``CrewStore.load`` answers ``{}`` for either, and
    # ``load_for_write`` accepts exactly ``{}`` as the pre-created store rather than
    # refusing it for carrying no ``crews`` list -- without which the first launch on a
    # sealed install would be the one launch that could not start. Criterion 2 (a stale
    # sealed read fails toward refusal) holds as well: a reader frozen at ``{}`` finds no
    # crew and answers "no such crew" rather than acting on one.
    "microvm_crews.json",
    "computer_use.json",
    "oauth_endpoints.json",
    "aws_service_consent.json",
    # Absent until the operator first saves a deny setting, and while absent a sandbox
    # could create it with ``disable_all`` set. Criterion 2 is moot here: the host saves
    # by rename, which detaches this seal in a running sandbox (the ``config.json``
    # residual below), so in-sandbox readers see the saved rules, never a pinned ``{}``.
    "denied_commands.json",
    # The MCP page's server store, absent until the first server is added: while absent
    # a sandbox could create it holding a server of its choosing. Every reader answers
    # ``{}`` as an absent file (no servers), which is criterion 1; a reader frozen at
    # ``{}`` lists fewer servers than are there, which is criterion 2.
    "mcp.json",
    "decisions_consent.json",
    # The owner's memory egress consent: absent until the first remote provider is
    # chosen, and while absent a sandbox could create it holding a grant. Its writer
    # rewrites in place, so a sandboxed reader sees the owner's record under the seal.
    "memory_provider_consent.json",
    # The duplex voice provider the owner picked, absent until the first pick.
    "duplex_voice_choice.json",
    # The update armed for the next start: ``update_next_start.read`` answers an
    # absent, empty and unreadable record alike as nothing armed, so a pre-created
    # ``{}`` means what an absent file means (criterion 1); the writer publishes
    # through ``atomic_write`` (new inode), so a sandboxed reader frozen at ``{}``
    # under-reports the arm, which is narrower than the truth (criterion 2). Without
    # this entry the mount seal skips the absent leaf, which is the default before
    # any click, leaving it creatable from inside the sandbox.
    "update_next_start.json",
    # The per-chat steering switch-offs: ``steering_off._read_all`` reads an absent
    # store and a ``{}`` one alike as nothing switched off (an empty or unreadable
    # one fails closed instead), so a pre-created ``{}`` means exactly what an absent
    # file means (criterion 1); the writer rewrites the existing record on its inode
    # (``atomic_write.rewrite_in_place``),
    # so the read-only mount stays on the same inode, and no in-sandbox code reads the
    # record anyway -- the gateway reads it outside the sandbox (criterion 2).
    # Without this entry the Linux mount seal skips the absent leaf, the default
    # before any switch-off, leaving it creatable from inside.
    "chat_steering_off.json",
    # The owner's YOLO confirmation acknowledgement: ``yolo_ack.read_acknowledged``
    # reads an absent record, ``{}`` and an unreadable one alike as not acknowledged
    # (criterion 1); the writer rewrites it in place, so the read-only mount stays on
    # the same inode, and no in-sandbox code reads it (criterion 2).
    "yolo_ack.json",
    # The Shared Crew preview switch: ``preview.read_stored`` reads an absent,
    # empty and unreadable store alike as OFF, so a pre-created ``{}`` means
    # exactly what an absent file means (criterion 1); the writer rewrites an
    # existing record in place (``preview.write_stored``), so the read-only mount
    # stays on the same inode and a sandboxed reader sees the owner's choice,
    # never a writable copy (criterion 2).
    "shared_crew_preview.json",
    # Consent to forward SSH_AUTH_SOCK: ``ssh_auth_sock_consent.is_granted``
    # reports no consent for an absent, empty, AND unreadable store alike, so a
    # pre-created ``{}`` means exactly "not forwarded" (criterion 1); the writer
    # rewrites an existing record in place (``atomic_write.rewrite_in_place``), so
    # the read-only mount stays on the same inode and a sandboxed reader sees the
    # owner's choice, never a writable copy (criterion 2). Without this entry the
    # Linux mount seal skips the absent leaf
    # -- the DEFAULT before any grant -- leaving it creatable from inside the
    # namespace sandbox.
    "ssh_auth_sock_consent.json",
    # The project-hooks choice satisfies both criteria the same way:
    # ``project_hooks_consent`` reads a pre-created ``{}`` as no choice, what an
    # absent file means (criterion 1); an unreadable record reads as hooks off,
    # narrower still. The writer rewrites the record IN PLACE (same inode), so the
    # read-only bind of this name keeps covering it after a save (criterion 2). The
    # name is on ``_CREW_READONLY_LEAVES`` and ``_CREW_CHILD_WITHHELD_LEAVES``, so no
    # sandbox mode can write it.
    "project_hooks_consent.json",
    # The credential-redaction setting: ``redaction_switch.read_state`` reads an
    # absent record and an empty one alike as the default, so a pre-created ``{}``
    # means exactly what an absent file means (criterion 1); the writer
    # rewrites an existing record in place (``redaction_switch.set_enabled``),
    # so the read-only mount stays on the same inode and a sandboxed reader
    # sees the owner's choice, never a writable copy (criterion 2).
    "credential_redaction.json",
    # The owner's MCP message-body fields: ``mcp_body_fields.owner_rows`` reads an
    # absent, empty, ``{}`` and unreadable store alike as no rows (criterion 1); the
    # writer rewrites it in place (``atomic_write.rewrite_in_place``), so the
    # read-only mount stays on the same inode and a sandboxed reader sees the owner's
    # rows, never a writable copy; a torn read reads as no rows (criterion 2).
    "mcp_body_fields.json",
    "settings_seeds.json",
    # The operator's grants of ``owner`` trust to a hand-configured app registry.
    # Satisfies both criteria the way ``ssh_auth_sock_consent.json`` does:
    # ``registry._granted_owner_repos`` reads an absent, empty, AND ``{}``-versioned
    # document alike as NO grants (a ``{}`` carries no matching ``version``), so a
    # pre-created ``{}`` means exactly "no registry is owner-trusted" (criterion 1);
    # the writer publishes through ``atomic_write`` (new inode), so a sandboxed reader
    # frozen at ``{}`` keeps every hand-configured registry at the credential-free
    # ``index`` tier even after the operator grants one -- narrower than the truth
    # (criterion 2). Without this entry the Linux mount seal skips the absent leaf --
    # the DEFAULT before any grant -- leaving it creatable from inside the namespace
    # sandbox, which is exactly the write the read-only listing exists to deny.
    "registry_trust.json",
    # The runtime config and its overlay. Criterion 1: ``KiroCrewConfig.load()`` yields
    # the same defaults for ``{}`` as for an absent file, and an empty overlay overrides
    # nothing; the gateway creates ``config.json`` at boot, so in practice only the
    # overlay is ever absent here -- which is exactly the name an agent would otherwise
    # create to win the merge. Criterion 2 is met in the only sense that matters for a
    # settings file: a sandboxed reader that sees an older document sees stale
    # SETTINGS (a crew roster, a probe timeout), never a looser CONFINEMENT, because
    # every decision these files feed that confines the agent -- its sandbox tier, app
    # admission, unsandboxed-exec -- is taken by the gateway outside the sandbox, which
    # reads the live file. Known Linux residual, shared with every leaf on this list:
    # the host publishes each save through ``atomic_write`` (temp + rename), and the
    # kernel detaches a file bind whose target is renamed over from another mount
    # namespace, so the seal holds from spawn until the NEXT gateway save of that file
    # and the name is then unsealed in that sandbox until it respawns. That save is
    # not only the operator's: the gateway saves on its own (boot migrations,
    # member-identity publication, memory-store provisioning) and an in-sandbox
    # agent can reach some of those paths through an ordinary tool call. The fix
    # for all sealed leaves at once is a read-only DIRECTORY bind, tracked separately.
    "config.json",
    "config.local.json",
    # The cloud launcher's config, and the leaf where an ABSENT file is the more
    # dangerous case: with no file there is no seal, so an agent could CREATE the
    # whole ``fargate`` block -- its own image beside the owner's real secret ARNs --
    # and the owner's next launch would deliver the model credential into it.
    # Criterion 1: ``CloudConfig.load()`` returns the same defaults for ``{}`` as for
    # an absent or unparseable file, and ``fargate_config()`` reads ``{}`` as no
    # block, so an empty document means exactly what an absent one means.
    # Criterion 2: a stale sealed read fails toward refusal. A pinned ``{}`` leaves a
    # sandboxed reader seeing no Fargate block and no saved profile even after the
    # operator writes one, so the lane stays UNREGISTERED and an in-sandbox launch
    # reads as unconfigured -- narrower than the truth, never wider.
    "cloud.json",
    # The fork-lineage sidecar satisfies both criteria the way
    # ``ssh_auth_sock_consent.json`` does: ``agent_state._read`` returns ``{}``
    # for absent, unreadable, AND an empty document alike, so a pre-created
    # ``{}`` means exactly "no lineage recorded" (criterion 1); the writer
    # publishes through ``atomic_write`` (new inode), so a sandboxed reader
    # frozen at ``{}`` under-reports fork status — which grants nothing, since
    # the write seal is what withholds forgery and it applies regardless
    # (criterion 2). Without this entry the Linux mount seal skips the absent
    # sidecar — the DEFAULT state before any fork — leaving it creatable from
    # inside the namespace sandbox.
    "agent_model_state.json",
    # The sidecar's advisory lock, same absent-file reasoning: the lock is
    # created on first use, so without pre-creation a sandbox spawned before
    # any lineage write finds it absent and creatable — and a sandbox-created
    # lock is exactly the replaced-inode attack the read-only seal exists to
    # stop. An empty lock file is absent-equivalent by definition: its content
    # is never read, only its identity is locked.
    "agent_model_state.json.lock",
    # The Connections tool-alias ownership record. Criterion 1: ``alias_record.load_claimed``
    # reads ``{}`` (no matching ``version``) as no claim, exactly as it reads an absent
    # file. Criterion 2: a reader frozen at ``{}`` claims nothing, so the rebuild keeps
    # every alias rather than deleting one, the direction ``alias_record`` invariant 4
    # already takes. The record is written only when the alias map changes, and only by
    # the gateway, so the file seal rarely sees a rename.
    "connections-tool-aliases.json",
)

#: The one masked leaf that carries its own argument (see the sibling-gap note
#: above): a DIRECTORY the gateway creates on demand, whose EMPTY state is
#: absent-equivalent because nothing but the gateway reads it -- it cuts a fresh
#: per-call subdirectory for one CLI transfer and removes it again. Left to lazy
#: creation, a sandbox spawned on a fresh install before the first transfer finds
#: the target absent, the ``sensitive_dirs`` loop skips it, and the directory the
#: gateway creates later appears INSIDE that running sandbox's view -- where a
#: same-UID agent can swap the transfer's destination for a link. Materialised
#: (empty, 0o700) before every namespace spawn instead, so the mask always has a
#: name to bind over.
#:
#: ``appearance-library`` is here for the same reason with a different consequence:
#: ``dashboard/appearances.py`` builds the crew library on FIRST USE, so an install
#: that has never imported a pack has no directory for the mask loop to bind over,
#: and the first import then creates it visible to every sandbox already running --
#: where a same-UID agent can ``rm -rf`` packs the user cannot get back. The store
#: tolerates finding its root already present and empty.
#:
#: ``quarantined-clones`` shares that first-use shape: the root is built when the
#: first clone is quarantined, so an install that has never had one offers the mask
#: loop no name, and the marker that must outlive an agent's process would be
#: created visible to every sandbox already running. Its resolver treats an
#: existing empty root as usable, and proves the root writable before certifying
#: any clone, so materialising it early changes nothing it relies on.
_CREW_PRECREATE_HIDDEN_DIR_LEAVES: tuple[str, ...] = (
    "transfer-staging",
    # The file viewer's diff cache and snapshot store, made on first use while
    # sessions already run; made empty first so their masks keep a target.
    "file-diff-cache",
    "file-snapshots",
    # The staging leaf releases 0.1.2 to 0.1.8 of the AWS Control app stage under, made
    # exactly like the one above so its mask keeps a target.
    "aws-control-staging",
    # Kiro Space store sign-ins: the store CLI creates the folder on the first sign-in,
    # usually while sessions already run, so it is made empty before the first spawn.
    "market-registries",
    # Browser Harness's runtime directory and Kiro's Chromium profile. Both are
    # created on the FIRST connect (``browser_harness.supervisor``), so a sandbox
    # spawned before the owner's first browse finds them absent, the
    # ``sensitive_dirs`` loop skips them, and the socket, the Windows IPC token and
    # the profile's cookies then appear INSIDE that running sandbox. Materialised
    # empty at 0700 so the bind has a target from the first spawn.
    "browser-harness-ipc",
    "browser-profile",
    "appearance-library",
    "quarantined-clones",
    # First created by the first member-born session's vouch, so a sandbox spawned
    # before then would otherwise see the directory appear unmasked.
    "vouched-executions",
    # The direct tailnet listener's certificate and key: made empty first so the mask has
    # a target before a sandbox that starts ahead of the first certificate request.
    "tailnet-tls",
    # md-notebook's write-staging directory, for the same reason and by the same rule: a
    # direct child of the data home, so the plain ``mkdir`` above is sound. Left to lazy
    # creation, a sandbox spawned before the first state write finds it absent, the
    # ``sensitive_dirs`` loop skips it, and the directory the backend creates later shows
    # up INSIDE that running sandbox — with the PAT staging window in it.
    _MD_NOTEBOOK_STAGING_LEAF,
    # The live-target stub's staging directory, by the same rule: created before the
    # first spawn so the mask has a mount target, and the temp the materialiser stages
    # in it is never visible to a running namespace.
    _LIVE_TARGET_STAGING_LEAF,
    # The auth stores' staging directory, by the same rule. Left to lazy creation, a sandbox
    # spawned before the first key or chain-state write finds it absent, the ``sensitive_dirs``
    # loop skips it, and the directory the gateway creates later shows up INSIDE that running
    # sandbox -- with the signing-key staging window in it.
    _AUTH_STORE_STAGING_LEAF,
    # The mediated-secret request directory, by the same rule: the gateway mints its key
    # (and the owner CLI publishes the policy) after a sandbox may already be running, so
    # the directory must exist, and be masked, before any namespace starts.
    _SECRET_REQUEST_POLICY_LEAF,
    # The self-update wheel staging directory, by the same rule: the engine first creates it
    # at an update, which can start while a sandbox is already running.
    _UPDATE_STAGING_LEAF,
    # The kept ``config.json`` versions, by the same rule: the first save can come later.
    "config-history",
    # The pending update approval, by the same rule: the first arm can come while a sandbox
    # is already running.
    "update-approval",
    # The first dashboard import may start after a sandbox; its mask needs a target now.
    "import-staging",
    # ``crew-panels`` is the same requirement seen from the mirror side of the
    # ceilings above: a read-only ceiling is materialised so the SEAL can apply,
    # a hidden leaf so the MASK can. The skip lands precisely on a fresh install,
    # where the agent could then create the directory itself and write what the
    # gateway later reads back as authoritative. Same failure the
    # ``panel-templates`` ceiling has, one list over.
    "crew-panels",
    # Panel dismissals, by the same rule and with a sharper version of the same
    # timing: this directory does not exist until the operator dismisses their
    # first card, so on every fresh install the mask loop finds the name absent
    # and skips it. A sandbox spawned in that window can then create the
    # directory itself and forge dismissals the gateway reads back as the
    # operator's, hiding runs from the panel. Materialising it empty gives the
    # bind a target from first boot.
    "panel-dismissals",
    # Released-session entries, for the same reason: created on the first release,
    # and an entry has the gateway delete the record it names.
    "released-sessions",
    # The kept-grant records and the user-stop mark, for the same reason: created on
    # the first grant or stop, and a record is what the next boot restores.
    "kept-grants",
    # The decision-card store, for the same reason: created on the first card, and a
    # card's answer becomes a turn in its Bot's chat.
    "decision-cards",
    # Append-only per-unit crew logs, and the hazard is the sharpest here: the
    # record is the AUTHORITY a reader trusts instead of re-deriving, and the
    # store creates this root on its first write. A sandbox spawned before that
    # write finds the name absent, the ``sensitive_dirs`` loop skips what does not
    # exist, and the mask is then vacuous for the life of that sandbox -- which can
    # itself create the directory and populate it with entries a conductor would
    # read as the gateway's. Materialising it empty at 0700 gives the bind a name
    # to cover before anything can write one. macOS needs no entry here: a
    # Seatbelt deny is a path rule that holds for a name that does not exist yet.
    "crew-log",
    # The chat_tag grants store writes by atomic rename of a sibling temp, so
    # the whole directory must exist before the isdir-guarded mask loop runs —
    # otherwise the first sandbox spawned before the first grant write sees an
    # unmasked leaf appear later.
    "tag-grants",
    # The pinned-order store is created on the first reorder, so it is
    # materialised here for the same reason as tag-grants.
    "pinned-order",
    # The owner-action grants store is created on the first grant, so it is
    # materialised here for the same reason as tag-grants.
    "owner-action-grants",
    # The crewmate-teams store is created on the first team the owner makes, so a
    # sandbox spawned before that finds the name absent and the mask is vacuous
    # for its lifetime; materialised empty at 0700 so the bind always has a
    # target.
    "crew-teams",
    # The crewmate records leaf is created by the first rules, goal or DM-binding
    # write (or by its one-time move from ``trust/``), so it is materialised empty
    # at 0700 for the same reason: an absent name gets no mask.
    "member-records",
    # The cross-process work root, and it needs this entry MORE than the stores
    # above rather than less: it is created lazily by the first ``allocate_work``
    # call, so on a fresh home the leaf is absent at every spawn until some job
    # allocates, the ``isdir``-guarded ``sensitive_dirs`` loop skips what does not
    # exist, and the mask is vacuous for the life of those sandboxes. The
    # ``scratch`` sibling carries no entry because every spawn allocates one, so
    # that root exists by construction; nothing allocates a work directory for a
    # spawn. Left absent, a sandboxed agent could itself create the directory at a
    # key it expects a job to use -- keys are deterministic by design -- and, since
    # the allocation marker that distinguishes this module's own tree is a name in
    # the code, plant that too, so ``allocate_work`` rejoins the planted tree rather
    # than refusing it. Materialised empty at 0700 before every spawn so the bind
    # always has a target.
    "work",
    # The refused-inbound spool root, and its consequence is the sharpest kind: the
    # store is created by its own first write, so on a host where no inbound message
    # has been refused the name is absent, the ``isdir``-guarded ``sensitive_dirs``
    # loop skips it, and the mask is vacuous for the life of every sandbox spawned
    # first. One of those can create the directory ITSELF and leave an entry the
    # gateway reads on the next start and quotes verbatim, as the operator's own
    # words, into a conversation the egress recheck still authorizes. The module's
    # own refusals do not reach this shape -- they refuse a LINK at the directory,
    # the leaf or the lock, and a directory an agent created is a real directory
    # holding a plain single-linked file. Materialised empty at 0700, which is what
    # the spool's own ``restrict_to_owner=True`` writes already require of it; its
    # readers open the leaf inside, so an empty root reads exactly as an absent one.
    "inbound-spool",
    # The private desktop's root: created by the gateway when it first registers the
    # desktop, which may be after a sandbox started, so it is made empty at 0700 for the
    # mask to cover. Every start makes its own directory inside, so an empty root reads
    # as "never started".
    "computer-use-desktop",
    # The attach lane's ssh control sockets: made on the first run on an attached host,
    # usually while sessions already run, so made empty at 0700 for the mask to cover.
    "ssh-attach",
    # The resource-subscription store has the same lazy first-write shape. Its
    # empty directory is absent-equivalent because readers key on subscriptions.json;
    # precreation gives the hidden mask a target before an agent can plant records.
    "mcp-resource-subscriptions",
    # The Event service's directory has the same lazy first-write shape.
    "events",
    # The secret vault: the vault key and every stored secret. ``SecretVault`` creates
    # this directory on the owner's FIRST stored secret, so on a home with none yet the
    # ``isdir``-guarded ``sensitive_dirs`` loop skips the name, and the key and ciphertext
    # written later appear unmasked inside every sandbox already running. The store makes
    # its key and ciphertext inside an existing directory exactly as inside a new one.
    ".vault",
    # The Kiro sign-in store (access and refresh tokens, in its own vault underneath).
    # ``TokenStore`` makes it on the first Crew sign-in, which is the same lazy shape as
    # ``.vault`` with the same result: a sandbox spawned before that sign-in would see the
    # tokens appear unmasked. ``make_owner_only_dir`` accepts the existing 0700 directory.
    "kas",
    # The rest of the mask list's direct-child directories whose store creates them on
    # first write rather than at gateway start. Each store treats an empty root exactly
    # as an absent one: it mkdirs with ``exist_ok`` before writing, and every reader
    # keys on the files inside, never on the directory itself.
    # ``test_sandbox_precreate_secret_dirs`` pins that every directory leaf on a mask
    # list is either here or made at boot.
    "ledger",
    "work-ledger",
    "browser-recordings",
    "cron-running",
    "workflow_library",
    "routing",
    "webhooks",
    "mcp-apps",
    "whatsapp",
    "backup",
    # The Web Push stores, written lazily on the first subscribe or key fetch; see
    # its entry in ``_CREW_HIDDEN_LEAVES``.
    "web-push",
    # The governance cache, masked in every tier and lifted READ-ONLY for an LTS
    # sandbox (``sandbox_tiers.enterprise_policy_cache_view``). Written on the first
    # successful fetch, so a sandbox spawned before then would find no name to mask or
    # seal and could create the directory and plant a ceiling there. An empty directory
    # is no cache to every reader (``read_cache_meta`` finds no document), and
    # ``make_owner_only_dir`` accepts the existing 0700 directory.
    "policy_cache",
)

#: The masked md-notebook leaves materialised before a namespace spawn, and what each
#: holds. This is the per-leaf argument the sibling-gap note above asks for: ``mount(2)``
#: cannot mask an absent path and the ``sensitive_files`` loop guards on ``isfile``, so an
#: ABSENT leaf gets NO mask, and a namespace that outlives the leaf's later creation reads
#: the real bytes — the PAT among them. No spawn gets these names back now (the Notes
#: state lives in its own declared ``data/state/``), and the stubs keep every mask
#: non-vacuous for a host still holding the old layout. Each document is its reader's
#: absent-equivalent, and ``md_notebook_state``'s moves are the only reader:
#:
#:   * ``vaults.json`` — ``_read_vaults_sync`` returns ``[]`` for absent (OSError) and
#:     for ``[]`` alike;
#:   * ``settings.json`` — ``_load_settings_sync`` returns the defaults for absent and
#:     reads ``{}`` as every-field-default;
#:   * ``pat`` — ``_read_pat_sync`` maps absent (OSError) and empty (``"" or None``) both
#:     to ``None``.
#:
#: The STALE-read criterion that excludes most hidden leaves does not arise: the agent's
#: view is the pinned empty MASK file either way, never this document, which is exactly
#: the mask's intent.
#:
#: The files now sit INSIDE the wholly-masked state directory, which gets its own mount
#: target from :data:`_CREW_PRECREATE_HIDDEN_DIR_LEAVES`. Each still gets a regular-file
#: stub, so a link or special file at a state name is refused before launch, and the
#: gateway's legacy move (``md_notebook_state``) treats these exact bytes as "no state".
#:
#: The retired bare names get the same stubs, so their masks always mount: an absent bare
#: name would let an agent create a file or a link there, and a link at a masked leaf
#: refuses every later spawn. The legacy move skips a stub source, so a stub is never moved.
_MD_NOTEBOOK_PRECREATE_CONTENT: dict[str, bytes] = {
    f"{_MD_NOTEBOOK_STAGING_LEAF}/pat": b"",
    f"{_MD_NOTEBOOK_STAGING_LEAF}/vaults.json": b"[]\n",
    f"{_MD_NOTEBOOK_STAGING_LEAF}/settings.json": b"{}\n",
    f"workspace/{MD_NOTEBOOK_APP_NAME}/pat": b"",
    f"workspace/{MD_NOTEBOOK_APP_NAME}/vaults.json": b"[]\n",
    f"workspace/{MD_NOTEBOOK_APP_NAME}/settings.json": b"{}\n",
}
assert set(_MD_NOTEBOOK_PRECREATE_CONTENT) == set(_MD_NOTEBOOK_STATE_LEAVES) | set(
    _MD_NOTEBOOK_RETIRED_STATE_LEAVES
)

#: The masked live-target pointer materialised before a namespace spawn, and what it
#: holds. Same gap as :data:`_MD_NOTEBOOK_PRECREATE_CONTENT` closes, arrived at from the
#: opposite direction: the ``sensitive_files`` loop guards on ``isfile``, so an ABSENT
#: pointer gets NO mask, and a namespace that outlives the pointer's later creation sees
#: the real file in a directory it can write. For md-notebook that gap leaks a secret; for
#: this leaf it hands over a code-execution input — the pointer names the checkout the
#: gateway ``execve``s into, so an agent that writes one chooses what the host runs next.
#:
#: That gap was never vacuous for THIS leaf: the crew data-home root is writable in every
#: sandbox (an in-sandbox ``atomic_write`` stages its temp there), so with the pointer
#: absent an agent shell can simply create one. The pointer's legitimate writer is now the
#: gateway process (Dev Fleet's in-gateway cutover route); the sandboxed backend and its
#: build children are readers at most, and only through that route.
#:
#: A DIRECT child of the data home, so :func:`_publish_empty_ceiling` needs no
#: intermediate-component walk — the hazard :func:`_materialize_md_notebook_mask_targets`
#: guards against (an agent-writable ancestor swapped for a link) has no path here.
#:
#: The document is the pointer's absent-equivalent by construction rather than by
#: coincidence: ``live_target.NO_TARGET_DOCUMENT`` is defined for this purpose and
#: ``read_target_reason`` answers ``(None, None)`` for it, exactly as for an absent file —
#: no boot warning, no "unusable pointer" in the fleet view. Spelled as a literal here for
#: the reason the leaf name is (this module does not import the config-loader chain);
#: ``test_sandbox_dev_fleet_live_target.py`` pins the two equal.
_LIVE_TARGET_PRECREATE_CONTENT: bytes = b'{\n  "checkout": null\n}\n'

#: What a materialised ceiling holds — the empty JSON object every reader above
#: already treats as its absent default. NOT a zero-byte file, which is not valid
#: JSON and would read as CORRUPT rather than as absent.
_EMPTY_CEILING_DOCUMENT: bytes = b"{}\n"

#: Ceilings an enforced harness's credential mask hides although an empty stand-in reads
#: as a broken policy, not as no file. See :func:`_created_documents`.
_CREW_MASKED_PLACEHOLDER_LEAVES: tuple[str, ...] = ("security_policy.json", "app_admission.json")

#: Prefix of the in-flight temp ``_publish_empty_ceiling`` stages in its target's
#: parent. Named so a sweep of that directory can tell a gateway-owned temp mid-publish
#: from an orphan it is meant to remove.
_CEILING_TEMP_PREFIX: str = ".kirocrew-ceiling-"


def _ceiling_document(target: str) -> bytes:
    """The document a materialised file ceiling at *target* holds."""
    # Call-time, here and below, so the facade's census of this module's names is unchanged.
    from kiro_crew.home_policy_placeholder import PLACEHOLDER

    is_policy = os.path.basename(target) == "security_policy.json"
    return PLACEHOLDER if is_policy else _EMPTY_CEILING_DOCUMENT


def _created_documents(hidden: tuple[str, ...]) -> dict[str, str]:
    """The document the launcher creates for each policy file among the *hidden* paths.

    A mask binds an empty file, which Crew's own servers inside the sandbox read as a
    broken policy and refuse to start. So the namespace launcher compares the file it
    pinned with this document, and when it holds nothing else, puts a read-only copy of
    the document there in place of the empty file. The host's file is masked either way,
    so what an operator writes into it later stays hidden.
    """
    return {
        path: _ceiling_document(path).decode("ascii")
        for path in hidden
        if os.path.basename(path) in _CREW_MASKED_PLACEHOLDER_LEAVES
    }


def _make_nested_ceiling_parent(target: str) -> None:
    """Make the folder of a file ceiling listed below the data home's top level.

    Only for a leaf the table spells with a folder: ``apps``, which every reader takes
    empty as it takes it absent, and which the gateway makes at its start. An existing
    folder is left as it is. A failure is the caller's to refuse, by its parent check.
    """
    for leaf in _CREW_PRECREATE_READONLY_FILE_LEAVES:
        if "/" in leaf and os.path.normpath(target).endswith(os.sep + os.path.normpath(leaf)):
            with contextlib.suppress(OSError):
                os.mkdir(os.path.dirname(target), 0o700)


def _move_into_place(tmp: str, target: str) -> None:
    """Give the finished file *tmp* the name *target*, or raise; never over another file.

    In one step, so the file never has two names. Spawns start together on a new data
    home, and each one refuses or warns about a file with a second hard link: after an
    ``os.link`` and before the unlink, that second link would be this gateway's own temp.

    Where the exclusive rename is unavailable (NFS, SMB, FUSE, a container that blocks
    the call) it is ``os.link`` after all: as exclusive, but with that moment. *tmp* is
    then still there, for the caller to remove.
    """
    directory = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    tmp_dir, tmp_name = os.path.split(tmp)
    target_dir, target_name = os.path.split(target)
    try:
        tmp_fd = os.open(tmp_dir, directory)
        try:
            target_fd = os.open(target_dir, directory)
            try:
                platform_compat.rename_noreplace(
                    tmp_name, target_name, src_dir_fd=tmp_fd, dst_dir_fd=target_fd
                )
            finally:
                os.close(target_fd)
        finally:
            os.close(tmp_fd)
    except FileExistsError:
        raise
    except (OSError, NotImplementedError):
        os.link(tmp, target)
