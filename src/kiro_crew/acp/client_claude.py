"""``class ClaudeAcpClient``: the per-session client for claude-agent-acp.

``AcpClient`` is the client every per-session backend shares. Everything that only a
claude-agent-acp session does lives here instead: the ``settings.local.json`` seed and
its ownership, the session envelope (``_meta``), the starting-mode pin, the requested
``auto`` mode it applies and follows, the MCP array claude reads, its compaction notices
and its steering floor. ``ClaudeAcpClient`` binds its Claude-only steps here and
overrides existing ``AcpClient`` seams for the ordering that requested ``auto`` needs.
Building ``AcpClient`` for the claude backend builds this
class (``AcpClient.__new__``), so no caller names it.

The members are bound from the claude owner modules (``client_claude_session``,
``client_claude_session_name``, ``client_claude_seed``, ``client_seed_ownership``,
``client_claude_mode`` and
``client_claude_mode_seams``) the way
``AcpClient`` binds its own owners, and the class keeps the facade as its module for
reprs, pickles and type hints.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.acp import claude_queued_steer as _claude_queued_steer
from kiro_crew.acp import client_claude_mode as _client_claude_mode
from kiro_crew.acp import client_claude_mode_seams as _client_claude_mode_seams
from kiro_crew.acp import client_claude_seed as _client_claude_seed
from kiro_crew.acp import client_claude_session as _client_claude_session
from kiro_crew.acp import client_claude_session_name as _client_claude_session_name
from kiro_crew.acp import client_claude_session_reissue as _client_claude_session_reissue
from kiro_crew.acp import client_claude_starting_mode as _client_claude_starting_mode
from kiro_crew.acp import client_claude_turn as _client_claude_turn
from kiro_crew.acp import client_new_conversation as _client_new_conversation
from kiro_crew.acp import client_seed_ownership as _client_seed_ownership
from kiro_crew.acp.client_class import AcpClient, logger
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE


class ClaudeAcpClient(AcpClient, serves=ACP_BACKEND_CLAUDE):
    """The ``AcpClient`` of a claude-agent-acp session."""

    # The facade is the class's import path, so pickles and reprs keep naming it.
    __module__ = "kiro_crew.acp.client"

    # Written by the claude adapter at launch, read back by the settings writer
    # and the handshake through ``getattr`` with an empty default.
    _claude_adapter_argv: tuple[str, ...]
    _claude_adapter_disk_version: str
    # Fields first set by a member an owner module defines, declared so the class names them.
    _claude_shipped_restrictions: frozenset[tuple[str, str]]
    _claude_shipped_hold: Any
    _claude_seed_denies_left_out: frozenset[str]
    _claude_seed_denies_left_out_pending: frozenset[str]
    _claude_project_hold_by_hold: bool
    _adopted_substitute_model: str

    #: This backend seeds (and must re-seed) a per-session settings file.
    _seeds_local_settings = True
    #: A start Claude Code refuses for settings over stdin starts again in the flag
    #: (``client_claude_mode_seams``), so this client may send them over stdin.
    _claude_restarts_on_stdin_refusal = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # The permission mode the caller asked for (``AcpClient._permission_mode``):
        # None = nothing asked for a mode, so _write_claude_local_settings seeds
        # defaultMode "default" unless another settings file picks the mode, and then
        # seeds none and the session starts in that file's mode. With
        # KIROCREW_CC_PIN_INHERITED_MODE on, _pin_claude_starting_mode
        # then moves a session carrying Crew's tools that starts in "auto" or
        # "bypassPermissions" to "default". A Side Chat session
        # (``_side_read_only``) starts with only the read built-ins and no MCP
        # server, and its mode is pinned to ``default``. A sub-agent spawned with
        # ``include_memory=false`` (``_include_memory``) gets an envelope that turns
        # Claude Code's auto-memory off, and a sub-agent run (``_subagent_run``) one that
        # leaves out the built-ins it has no use for.
        #
        # That Side Chat session's sensitive-path deny rules, built off the loop
        # before its launch (_prepare_claude_side_read_denies). Empty until then,
        # and a side session whose envelope would carry none is not started.
        self._claude_side_read_denies: tuple[str, ...] = ()
        # True when either file-ask build failed for the next session envelope.
        self._claude_file_asks_incomplete = False
        # Credential-path ask rules (_prepare_claude_credential_asks); empty if unbuilt.
        self._claude_credential_asks: tuple[str, ...] = ()
        # Write-protected ask rules (_prepare_claude_write_asks); empty if unbuilt.
        self._claude_write_asks: tuple[str, ...] = ()
        # Those of either set that spell the home folder a second way (_respelled_home_asks).
        self._claude_respelled_asks: frozenset[str] = frozenset()
        # The write-protected asks the cuts leave out first (_ask_cuts).
        self._claude_write_asks_cut_first: frozenset[str] = frozenset()
        # A Bot worker session's held-limit asks, read off the loop before each
        # envelope (_prepare_claude_held_asks).
        self._claude_held_asks: tuple[str, ...] = ()
        # Whether those held limits cover MCP, so the session runs strictMcpConfig.
        self._claude_held_mcp = False
        # The agent's own spec prompt for the envelope's systemPrompt, resolved off
        # the loop before each envelope (_prepare_claude_own_prompt); "" for none.
        self._claude_own_prompt = ""
        # Project-file holds are read off-loop before each session envelope.
        self._claude_held_project_servers: tuple[str, ...] = ()
        # Whether that file exists but cannot be read, so the session runs strictMcpConfig.
        self._claude_project_mcp_unreadable = False
        # Whether a settings file keeps this session's commands in Claude Code's own
        # sandbox, recorded at spawn. True until then, so an unread answer never
        # turns that sandbox off (_claude_session_meta).
        self._claude_keeps_commands_in_own_sandbox = True
        # The folder's own .claude settings files left out until the owner says
        # yes, read off-loop before each envelope (claude_project_settings_gate).
        self._claude_project_settings_hold: Any = None
        # Crew's own seed, carried inline when that hold leaves the local tier out.
        self._claude_project_settings_seed: dict[str, Any] | None = None
        # True once this session has CREATED <work_dir>/.claude/settings.local.json
        # itself. Only then does reset remove it, and only then does a re-seed
        # overwrite it. The writer refuses a path that already holds a file it did
        # not author, so Crew never owns the undo for someone else's project
        # settings -- see _write_claude_local_settings.
        self._claude_settings_authored = False
        # The (st_dev, st_ino) of <work_dir>/.claude when this session's seed write
        # created it, so the teardown removes that same folder once nothing else is
        # left in it; None when the folder was already there.
        self._claude_settings_dir_identity: tuple[int, int] | None = None
        # True while the project owns settings.local.json and this session leaves
        # that file out of its setting sources, carrying Crew's settings inline in
        # ``_claude_inline_settings`` instead -- see _exclude_foreign_local_settings.
        self._claude_local_settings_excluded = False
        # True when that file is another open Crew session's seed and the folder's
        # settings hold decides ``settings.json`` (_exclude_foreign_local_settings).
        self._claude_project_tier_by_hold = False
        # True when the last exclusion left out another Crew session's seed and this
        # client requested ``auto``. The envelope takes it for the session it starts
        # (_claude_session_meta), which keeps ``auto`` on that answer until it is
        # replaced: no re-seed in between changes it.
        self._claude_exclusion_keeps_auto_pending = False
        self._claude_exclusion_keeps_auto = False
        # True for a session that would have kept it but whose envelope left some of its
        # own file asks out: it stays held to ``default``, whatever a re-seed finds.
        self._claude_exclusion_asks_left_out = False
        self._claude_inline_settings: dict[str, Any] | None = None
        # The project file's own ask rules among them, which the envelope never drops
        # to fit the command line (client_claude_session._inline_settings_for_delivery).
        self._claude_inline_project_asks: frozenset[str] = frozenset()
        # Whether the last exclusion's project rules were past the argv budget even
        # without Crew's own file asks, and whether a start was refused for sending
        # such settings over stdin beside the launcher's own ``--settings``. The
        # refusal is kept for the client's life: the launcher does not change.
        self._claude_rules_past_budget = False
        # The left-out project files with deny or ask rules, and how many each has.
        self._claude_rules_files: tuple[tuple[str, int], ...] = ()
        self._claude_stdin_settings_refused = False
        # Whether the last envelope sent its settings over stdin (_claude_session_meta).
        self._claude_sent_settings_over_stdin = False
        # Whether Claude Code refused this session's settings over stdin, so its later
        # starts pass them in --settings; kept for the client's life
        # (client_claude_mode_seams._start_again_with_settings_in_flag).
        self._claude_settings_in_flag = False
        # Whether the last envelope's settings could go over stdin and fit the argv
        # budget whole, and whether Claude Code refused a resume's settings over stdin,
        # so its later starts pass settings that fit in --settings and send the rest
        # over stdin; kept for the client's life (client_claude_mode_seams._initialize_session).
        self._claude_sent_settings_fit_argv = False
        self._claude_whole_settings_in_flag = False
        # Caps a held load's retry at one (client_claude_mode_seams._classify_load_refusal).
        self._claude_load_refusal_retried = False
        # Whether the last envelope's inline settings, with Crew's own seed carried for
        # a held repository-root file, were past the budget only because of Crew's own
        # file asks (_claude_session_meta).
        self._claude_own_asks_past_budget = False
        # Whether the last session envelope sent left the project tier in, so
        # Claude Code loads the project's own memory files (_claude_session_meta).
        self._claude_project_memory_loaded = False
        # The user's own memory files as read before the session starts
        # (_prepare_claude_held_asks), and the ones that envelope lets Claude Code
        # load: all with the user tier in, else none (_claude_session_meta).
        self._claude_user_memory_on_disk: frozenset[str] = frozenset()
        self._claude_user_memory_loaded: frozenset[str] = frozenset()
        # Whether the environment the process was launched with lets it load them,
        # recorded at spawn: ``agent.env`` may have changed since. False until then,
        # so an unread answer keeps Crew's own copy.
        self._claude_process_loads_user_memory = False
        self._claude_cli_named = False
        # Recorded at spawn; keys claude_mod.stdin_settings_refused.
        self._claude_cli_identity: tuple[str, int, int, int, int] | None = None
        # Whether that envelope left the held local source out, so Crew carries
        # CLAUDE.local.md; None until an envelope is built (_claude_session_meta).
        self._claude_local_memory_held: bool | None = None
        # The chat notice when the exclusion runs a requested ``auto`` in
        # ``default`` (_exclude_foreign_local_settings); "" otherwise.
        self.claude_mode_pinned_notice = ""
        # The user's config directory the process reads, recorded by the launch; None
        # until then, when the gateway's own is read.
        self._claude_config_dir: Path | None = None
        # Set at a start's first model refusal (_retry_after_model_substitution).
        self._listed_models: _client_claude_session_reissue.ListedModels | None = None
        # Why this session's MCP array is withheld and what the person can do,
        # set where the seed declines (``settings_withheld_reason``); None otherwise.
        self._claude_tools_withheld_reason: tuple[str, str] | None = None
        # The mode the adapter confirmed this session in, or None. A requested-auto
        # session follows every mode report off the wire while watched. A report
        # during start is restored before the first prompt; after start settles, a
        # report that lands in a mode the session may not hold stops the captured
        # process before its reader can dispatch an agent-started turn.
        self._claude_confirmed_mode: str | None = None
        # The mode the session's latest bounded mode report names, written by
        # _track_claude_starting_mode and _read_message; only the unasked-call audit reads it.
        self._claude_reported_mode: str | None = None
        self._claude_mode_watched = False
        self._claude_mode_restore_due = False
        # Set by the installed-policy deny hook for the process it queued to stop,
        # until that session is found asking or another one starts. The same task
        # slot stops a settled requested-auto session that reports a mode it may not
        # hold; the captured process keeps either stop from reaching a replacement.
        self._claude_policy_deny_due = False
        # The process whose policy denial is already recorded, so the deny hook and the
        # pre-prompt restore write one record for it between them.
        self._claude_policy_denial_recorded_for: Any | None = None
        self._claude_policy_stop_task: asyncio.Task[bool] | None = None
        self._claude_policy_stop_process: Any | None = None
        self._claude_policy_stop_is_policy = False
        self._claude_move_stop_task: asyncio.Task[None] | None = None
        self._claude_move_stop_process: Any | None = None
        # The response whose starting mode was pinned, retained until the
        # Claude-owned drain applies the requested mode after the startup model.
        self._claude_start_response: dict[str, Any] | None = None
        # The name this session was last given (client_claude_session_name). True while a
        # ``session/new`` is built: only that envelope names the session.
        self._claude_named_as = ""
        self._claude_names_new_session = False
        # The loop a new title is taken on, the lock its stored name is read under, the
        # renames in flight, and the name each rename request not answered yet carries, by
        # its id: _read_message takes the answer.
        self._claude_name_loop: asyncio.AbstractEventLoop | None = None
        self._claude_name_lock = asyncio.Lock()
        self._claude_name_tasks: set[asyncio.Task[None]] = set()
        self._claude_title_requests: dict[int, str] = {}
        # True from the read-back after the pin until the start's last step: a mode
        # report read meanwhile is restored by that start, not stopped
        # (_track_claude_starting_mode, _note_claude_mode_report).
        self._claude_mode_settling = False
        # A ``set_mode`` ``auto`` this session left unanswered and undone: an ``auto``
        # reported after that is moved back as well (_apply_claude_requested_mode).
        self._claude_auto_withdrawn = False
        # The user turned this session's Auto mode off from the dashboard; cleared when
        # the session starts again (leave_claude_auto_mode, _track_claude_starting_mode).
        self._claude_auto_mode_turned_off = False
        # The exact bytes this session last wrote to that path, held as the str
        # whose utf-8 encoding IS those bytes -- the writer emits binary so no
        # newline translation can come between the two on any platform. Creating
        # the file is not sufficient ownership on its own: a user can replace it
        # atomically (write-temp + rename) after the create, and the replacement is
        # theirs. So the flag says "Crew created it" and this says "and it is still
        # Crew's content" -- the re-seed and the reset unlink both require BOTH.
        self._claude_settings_written: str | None = None
        # True while a durable OWNER holder of this client's is still on disk for a
        # file whose bytes are not Crew's: a user replaced the seed and the hand-back
        # (``forget``, then ``release``) could not reach the sidecar. Authorship
        # drops the moment the bytes are observed foreign -- governance is about the
        # file, not the record -- so this carries the one thing teardown still owes:
        # another attempt at the hand-back. It feeds NO governance decision.
        self._claude_settings_claim_unrevoked = False
        # True while this session holds a durable reader lease on a sibling
        # Crew client's seed. The lease pins that file's lifecycle even after a
        # later byte re-validation fails, so it is deliberately distinct from
        # whether the current bytes still govern this session's permission
        # surface. A sharer never removes the owner's file or live claim.
        self._claude_settings_shared = False
        # True only while the sibling seed's CURRENT on-disk bytes have passed
        # byte-for-byte validation against this session's rendered permission
        # surface. Unlike the retained reader lease above, every re-validation
        # clears this flag on entry and only full success re-earns it; the MCP
        # array is withheld after every non-success exit.
        self._permission_surface_share_validated = False
        # Identity this client claims its seed under, in the durable record. Two
        # keyless clients share the default work_dir, so a token is what keeps
        # "Crew wrote it" from collapsing into "any Crew client may take it": the
        # durable record is for adopting an ORPHAN, and a sibling still running in
        # this process does not have one. Per instance and never reset -- a client
        # that re-spawns is the same owner across spawns.
        self._seed_owner = uuid.uuid4().hex
        # The built-ins a crewmate worker or a named agent keeps (``SessionProjection.builtin_tools``),
        # carried as claude's ``tools`` option; None keeps the harness's preset.
        self._claude_worker_builtin_tools: tuple[str, ...] | None = None
        # Set when the claude backend's "Compacting..." notice is seen inside a
        # turn and cleared by its terminal notice. Only a MANUAL /compact gets a
        # terminal from the adapter (see parse_claude_compaction_notice), so an
        # automatic mid-turn compaction leaves this armed and the dispatch loop
        # settles it with a synthetic `completed` at turn end. Without that, a
        # consumer showing a compacting state would never leave it.
        self._claude_compaction_pending: bool = False
        self._claude_native_compaction_id: str | None = None
        # What ``_harness_text_notice`` reads: the (adapter process, session, model)
        # on which text last named a ``messageId``, the model output since the
        # last "Compacting..." that tells its repeat from a new compaction, and
        # the reason of a failure whose copy Claude Code writes next.
        self._claude_named_text_on: tuple[object, ...] | None = None
        self._claude_output_since_start: bool = False
        self._claude_calls_at_start: int = 0
        self._claude_failure_copy: str = ""

    # Prove and hand back Crew's ownership of a claude settings seed on disk: ``kiro_crew.acp.client_seed_ownership``.
    _claude_local_settings_path = _client_seed_ownership._claude_local_settings_path
    _claude_settings_is_still_ours = _client_seed_ownership._claude_settings_is_still_ours
    _settings_path_bytes = staticmethod(_client_seed_ownership._settings_path_bytes)
    _expected_settings_fingerprint = _client_seed_ownership._expected_settings_fingerprint
    _withdraw_shared_reader_lease = _client_seed_ownership._withdraw_shared_reader_lease
    _rename_aside_noreplace = staticmethod(_client_seed_ownership._rename_aside_noreplace)
    _copy_aside_back_without_clobber = staticmethod(
        _client_seed_ownership._copy_aside_back_without_clobber
    )
    _discard_claude_settings_seed = _client_seed_ownership._discard_claude_settings_seed
    _hand_back_unrevoked_claim = _client_seed_ownership._hand_back_unrevoked_claim
    _settle_claude_settings_seed = _client_seed_ownership._settle_claude_settings_seed
    release_settings_seed_claim = _client_seed_ownership.release_settings_seed_claim
    _foreign_settings_owner = _client_seed_ownership._foreign_settings_owner
    _foreign_settings_is_crew_seed = _client_seed_ownership._foreign_settings_is_crew_seed
    settings_withheld_cause = _client_seed_ownership.settings_withheld_cause
    settings_withheld_reason = _client_seed_ownership.settings_withheld_reason
    _settle_claude_settings_seed_locked = _client_seed_ownership._settle_claude_settings_seed_locked

    @staticmethod
    def _settings_path_holds(
        path: Path, expectation: tuple[int, str] | None, *, dir_fd: int | None = None
    ) -> bool:
        """Whether *path* still holds exactly the ``(size, sha256)`` in *expectation*.

        Split out from :meth:`_claude_settings_is_still_ours` so the teardown
        transaction can be a pure function of arguments captured before it starts.
        It runs in a thread while the client clears its instance flags, so a version
        that re-read ``self`` could decide ownership against state that changed
        underneath it. ``None`` means Crew has no claim to check, which reads as
        "not ours".
        """
        return ClaudeAcpClient._settings_path_bytes(path, expectation, dir_fd=dir_fd) is not None

    @staticmethod
    def _claim_pathname_if_ours(
        path: Path, expectation: tuple[int, str] | None, *, parent_fd: int | None = None
    ) -> tuple[Path, tuple[int, int]] | None:
        """Atomically move *path* aside into a fresh name; return it IFF it is Crew's.

        Closes the window between an ownership check and the delete or overwrite that
        acts on it. ``_settings_path_holds`` verifies bytes by PATHNAME, but the delete
        or re-seed then mutates that same pathname a moment later -- and a user who
        atomically replaced the file in between would have their settings deleted or
        clobbered. ``os.replace`` captures whatever is at the pathname in ONE atomic
        step, so verifying the MOVED inode cannot then race: its bytes are fixed. A
        match is Crew's own seed (the caller deletes or replaces the moved file); a
        mismatch is a replacement that raced in, and it is put back untouched.

        The capture destination is a FRESH random name created with ``O_EXCL`` in
        the same directory, so it is a pathname this process just created and provably
        did NOT pre-exist. A fixed sibling name (e.g. ``<name>.crew-gc``) could name a
        file the project already owns, and ``os.replace`` onto it would clobber that
        file atomically -- relocating the very data loss this helper prevents one
        pathname over. ``os.replace`` onto our own fresh temp destroys only the empty
        temp we just made.

        Both names are reached through ONE pin on the parent folder
        (``client_claude_seed._seed_folder_entry``): *parent_fd* when the caller already
        holds it, as the seed write does across its move-aside and its write, and a pin
        taken here otherwise. A parent that is a link is refused, and one swapped for a
        link after the pin cannot move the temp, the rename or the byte check elsewhere.

        ``(aside, identity)`` -- the moved file and ``(st_dev, st_ino)`` captured at
        the move, which every later restore and cleanup pins against. ``None``
        (nothing for the caller to mutate) when the path is gone, cannot be moved, its
        folder cannot be pinned, or it holds a file that is not Crew's. A crash between
        the move and the caller's follow-up leaves at most one such ``.crew-gc`` temp
        beside the target, which the next session's fresh seed ignores.
        """
        aside = path.with_name(f"{path.name}.{uuid.uuid4().hex}.crew-gc")
        own_pin = parent_fd is None
        if parent_fd is None:
            try:
                # ``links_only``: a cloud-files folder is pinned as the folder it is.
                parent_fd = platform_compat.pin_directory(path.parent, links_only=True)
            except OSError:
                return None
        try:
            target, at = _client_claude_seed._seed_folder_entry(path.parent, aside.name, parent_fd)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(target, flags, 0o600, **at)
            except OSError:
                return None
            tmp_st = os.fstat(fd)
            os.close(fd)
            try:
                if at:
                    os.replace(path.name, target, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                else:
                    os.replace(path, aside)
            except OSError:
                # Nothing to capture (path gone, or it cannot be moved): drop the empty
                # temp so a refusal never litters a stray file beside the target.
                with suppress(OSError):
                    pinned_fs.unlink_verified_by_name(
                        path.parent, aside.name, (tmp_st.st_dev, tmp_st.st_ino)
                    )
                return None
            try:
                moved = os.stat(target, follow_symlinks=False, **at)
                moved_ident = (moved.st_dev, moved.st_ino)
            except OSError:
                # The moved entry vanished under us (a racing unlink): nothing left
                # to validate or restore. The empty temp name is gone with it.
                return None
            if ClaudeAcpClient._settings_path_holds(aside, expectation, **at):
                return aside, moved_ident
        finally:
            if own_pin:
                os.close(parent_fd)
        # Not Crew's after all: a replacement raced in, or the user's own file --
        # a different regular file, a symlink the verifying open refuses to
        # follow, a file of any size. Put the moved entry back AS IT IS, without
        # clobbering whatever else may have taken the vacated name in the
        # meantime. No-clobber preserves the NEWER occupant and keeps the moved
        # entry recoverable beside it, where a replace-semantics restore would
        # silently destroy the newer one.
        ClaudeAcpClient._restore_aside_without_clobber(aside, path, moved_ident)
        return None

    def project_settings_excluded_cause(self) -> str:
        """Why this session leaves every project settings tier out, or ``""``.

        Non-empty when the session took the exclusion path for a ``settings.local.json``
        Crew does not own (``_exclude_foreign_local_settings``, or a shared-runtime
        session's ``_session_mcp_excludes_local``): no owner's yes makes the folder's
        own settings load then. A str, so the shared runtime's harness-state read
        (``AcpSessionProvider._harness_state_text``) forwards it. ``""`` when the
        folder's settings hold decides ``settings.json`` (``_claude_project_tier_by_hold``).
        """
        if getattr(self, "_claude_project_tier_by_hold", False) is True:
            return ""
        if getattr(self, "_claude_local_settings_excluded", False) is True or (
            getattr(self, "_session_mcp_excludes_local", False) is True
        ):
            return "settings.local.json is not Crew's"
        return ""

    def project_memory_source(self) -> str:
        """``"project"`` while :attr:`loads_project_memory` holds, else ``""``. A str, so
        the shared runtime's harness-state read forwards it (``AcpProvider``)."""
        return "project" if self.loads_project_memory else ""

    @property
    def loads_project_memory(self) -> bool:
        """Whether the last ``session/new`` or ``session/load`` envelope sent carried no
        ``settingSources``, so the adapter's default user, project and local sources
        apply and Claude Code loads the project's ``CLAUDE.md`` files itself."""
        return getattr(self, "_claude_project_memory_loaded", False)

    def user_memory_stamps(self) -> str:
        """:attr:`user_memory_loaded` NUL-joined. A str, so the shared runtime's
        harness-state read forwards it (``AcpProvider``)."""
        return "\0".join(self.user_memory_loaded)

    @property
    def user_memory_loaded(self) -> frozenset[str]:
        """The user memory files Claude Code loaded with the last ``session/new`` or
        ``session/load`` envelope sent, each as
        :func:`~kiro_crew.steering_plan.claude_user_memory_stamps` names it. Empty when
        the envelope left the ``user`` source out."""
        return getattr(self, "_claude_user_memory_loaded", frozenset())

    def local_memory_state(self) -> str:
        """``"held"`` / ``"loaded"`` per :attr:`local_memory_held`, else ``""``. A str,
        so the shared runtime's harness-state read forwards it (``AcpProvider``)."""
        held = self.local_memory_held
        if held is None:
            return ""
        return "held" if held else "loaded"

    @property
    def local_memory_held(self) -> bool | None:
        """Whether the last envelope sent left the folder's held ``local`` source out,
        as the hold read for this session said; ``None`` before one is built."""
        held = getattr(self, "_claude_local_memory_held", None)
        return held if isinstance(held, bool) else None

    @property
    def steer_reaches_next_step(self) -> bool:
        """Whether a steer this session accepts reaches the model at its next step.

        True when the steer goes out as a queued ``session/prompt``
        (``acp.claude_queued_steer``): Claude Code reads it beside the next tool
        result without cancelling the running tool, so a caller must not cancel
        the turn to deliver it sooner (the Bot chat's steer grace)."""
        return _claude_queued_steer.ready(self)

    @property
    def _permission_surface_governed(self) -> bool:
        """Whether Crew controls this session's native permission surface.

        The precondition for delivering the ``mcpServers`` array, in either of
        its two shapes: this client authored ``settings.local.json`` itself
        (``_claude_settings_authored``), or the file's CURRENT on-disk bytes
        passed the sibling-seed validation
        (``_permission_surface_share_validated``). The durable reader lease is
        tracked separately in ``_claude_settings_shared`` because it survives a
        failed re-validation to keep the file pinned for a later re-earn, and the
        owner's un-revoked durable claim (``_claude_settings_claim_unrevoked``) is
        deliberately not read here either: it says a hand-back is still owed for
        a file already observed to be someone else's, never that Crew governs it.
        ``getattr`` on both governed flags because tests build clients without
        ``__init__``.

        A third shape governs without the file: the project owns it, and this
        session leaves it out of its setting sources
        (``_claude_local_settings_excluded``, see
        :meth:`_exclude_foreign_local_settings`). Its ``permissions.allow`` then
        never loads, so it cannot pre-approve a tool either.
        """
        return (
            getattr(self, "_claude_settings_authored", False)
            or getattr(self, "_permission_surface_share_validated", False)
            or getattr(self, "_claude_local_settings_excluded", False)
        )

    @property
    def _follows_requested_mode(self) -> bool:
        """Whether this session requested ``auto`` and follows every mode report it reads.

        Set by the read-back after the pin (:meth:`_track_claude_starting_mode`) and
        cleared when a start opens another session (:meth:`_forget_confirmed_mode`).
        ``getattr`` because tests build clients without ``__init__``.
        """
        return getattr(self, "_claude_mode_watched", False)

    # Author an ``AcpClient`` session's claude ``settings.local.json`` seed: ``kiro_crew.acp.client_claude_seed``.
    _share_settings_seed_if_identical = _client_claude_seed._share_settings_seed_if_identical
    _share_sibling_settings_seed = _client_claude_seed._share_sibling_settings_seed
    _retract_reseed = _client_claude_seed._retract_reseed
    _log_declined_share = _client_claude_seed._log_declined_share
    _render_claude_settings_payload = _client_claude_seed._render_claude_settings_payload
    _substitution_retry_model = _client_claude_seed._substitution_retry_model
    _write_claude_local_settings = _client_claude_seed._write_claude_local_settings
    _reseed_after_capture = _client_claude_seed._reseed_after_capture
    _seed_session_settings = _client_claude_seed._seed_session_settings

    @staticmethod
    def _restore_aside_without_clobber(aside: Path, path: Path, expect: tuple[int, int]) -> bool:
        """Put a moved-aside entry back under *path* without replacing a new occupant.

        A same-directory no-clobber rename (:meth:`_rename_aside_noreplace`), so a
        symlink, a directory or a file of any size the user placed at the settings
        path is restored exactly as it was captured -- no copy, no size cap, no read
        of its bytes -- and the aside name is consumed by the move. An occupant that
        arrived at the pathname while the entry was out is newer, so the rename
        refuses it and the moved entry stays recoverable beside it as ``.crew-gc``
        litter. Where no no-clobber rename primitive exists the restore falls back
        to the validated byte copy :func:`pinned_fs.put_back_no_clobber`, pinned to
        the moved inode *expect*; that path restores only a regular file.
        """
        try:
            if ClaudeAcpClient._rename_aside_noreplace(aside, path):
                return True
        except FileExistsError:
            back: str | None = pinned_fs.PUT_BACK_NAME_TAKEN
        except OSError:
            logger.warning("could not restore %s; it is at %s", path, aside.name)
            return False
        else:
            back = ClaudeAcpClient._copy_aside_back_without_clobber(aside, path, expect)
            if back is None:
                return True
        if back == pinned_fs.PUT_BACK_NAME_TAKEN:
            logger.info(
                "%s was recreated while Crew's seed was moved aside; leaving the new "
                "file in place (the moved seed remains at %s).",
                path,
                aside.name,
            )
            return False
        logger.warning("could not restore %s; it is at %s", path, aside.name)
        return False

    # The claude-agent-acp session contract an ``AcpClient`` keeps: ``kiro_crew.acp.client_claude_session``.
    _exclude_foreign_local_settings = _client_claude_session._exclude_foreign_local_settings
    _claude_adapter_below_setting_sources_floor = (
        _client_claude_session._claude_adapter_below_setting_sources_floor
    )
    _log_claude_adapter_below_floor = _client_claude_session._log_claude_adapter_below_floor
    _note_claude_adapter_version = _client_claude_session._note_claude_adapter_version
    _claude_session_needs_options = _client_claude_session._claude_session_needs_options
    _refuse_claude_session_below_floor_before_spawn = (
        _client_claude_session._refuse_claude_session_below_floor_before_spawn
    )
    _prepare_claude_side_read_denies = _client_claude_session._prepare_claude_side_read_denies
    _prepare_claude_held_asks = _client_claude_session._prepare_claude_held_asks
    _prepare_claude_own_prompt = _client_claude_session._prepare_claude_own_prompt
    _claude_session_meta = _client_claude_session._claude_session_meta
    _claude_session_excludes_local = _client_claude_starting_mode._claude_session_excludes_local
    _claude_set_mode = _client_claude_starting_mode._claude_set_mode
    _claude_stop_session = _client_claude_starting_mode._claude_stop_session
    _verify_claude_project_denies_unchanged = (
        _client_claude_starting_mode._verify_claude_project_denies_unchanged
    )
    _pin_claude_starting_mode = _client_claude_starting_mode._pin_claude_starting_mode
    _reassert_adapter_resolved_model = (
        _client_claude_session_reissue._reassert_adapter_resolved_model
    )
    _claude_session_mcp_servers = _client_claude_session._claude_session_mcp_servers
    _fork_session = _client_claude_session_reissue._fork_session

    # Apply a requested ``auto`` and follow the session's mode reports:
    # ``kiro_crew.acp.client_claude_mode``.
    _track_claude_starting_mode = _client_claude_mode._track_claude_starting_mode
    _note_claude_mode_report = _client_claude_mode._note_claude_mode_report
    _apply_claude_requested_mode = _client_claude_mode._apply_claude_requested_mode
    _restore_claude_asking_mode_if_due = _client_claude_mode._restore_claude_asking_mode_if_due
    _leave_claude_approving_mode_for_model_switch = (
        _client_claude_mode._leave_claude_approving_mode_for_model_switch
    )
    claude_auto_mode_confirmed = _client_claude_mode.claude_auto_mode_confirmed
    claude_auto_mode_turned_off = _client_claude_mode.claude_auto_mode_turned_off
    leave_claude_auto_mode = _client_claude_mode.leave_claude_auto_mode

    # The ``AcpClient`` seams this class overrides with Claude-owned behavior.
    _pins_starting_mode = True
    _ends_background_only_turns = True
    _harness_session_mcp_servers = _client_claude_session._harness_session_mcp_servers
    _harness_session_meta = _client_claude_session._harness_session_meta
    _retry_after_model_substitution = _client_claude_session_reissue._retry_after_model_substitution
    _reissue_naming_model = _client_claude_session_reissue._reissue_naming_model
    _next_listed_model = _client_claude_session_reissue._next_listed_model
    listed_model_notice = _client_claude_session_reissue.listed_model_notice
    _local_settings_exclusion = _client_claude_session._local_settings_exclusion
    _note_worker_builtin_tools = _client_claude_session._note_worker_builtin_tools
    _ensure_served_default = _client_claude_session_reissue._ensure_served_default
    _note_harness_adapter_version = _client_claude_session._note_harness_adapter_version
    _pin_starting_mode = _client_claude_session._pin_starting_mode
    _forget_confirmed_mode = _client_claude_mode_seams._forget_confirmed_mode
    _initialize_params = _client_claude_mode_seams._initialize_params
    _drain_notifications = _client_claude_mode_seams._drain_notifications
    _read_message = _client_claude_mode_seams._read_message
    _new_session_following_substitution = (
        _client_claude_mode_seams._new_session_following_substitution
    )
    rekey = _client_claude_mode_seams.rekey
    _push_model_config_option = _client_claude_mode_seams._push_model_config_option
    ensure_ready = _client_claude_mode_seams.ensure_ready
    _initialize_session = _client_claude_mode_seams._initialize_session
    _wait_for_response = _client_claude_mode_seams._wait_for_response
    _unasked_call_attribution = _client_claude_mode._unasked_call_attribution
    _session_excludes_local_settings = _client_claude_session._session_excludes_local_settings
    _write_settings_seed = _client_claude_seed._write_settings_seed
    _discard_settings_seed = _client_seed_ownership._discard_settings_seed
    _reset_settings_seed_state = _client_seed_ownership._reset_settings_seed_state
    _worker_settings_lag = _client_seed_ownership._worker_settings_lag
    # A fresh conversation on the live process: ``kiro_crew.acp.client_new_conversation``.
    new_conversation = _client_new_conversation.new_conversation

    # Name the session, and rename it with its chat: ``kiro_crew.acp.client_claude_session_name``.
    _claude_session_title_advertised = _client_claude_session_name._claude_session_title_advertised
    _prepare_claude_session_name = _client_claude_session_name._prepare_claude_session_name
    crew_title_stored = _client_claude_session_name.crew_title_stored
    _follow_claude_name = _client_claude_session_name._follow_claude_name
    _claude_send_session_title = _client_claude_session_name._claude_send_session_title
    _take_claude_title_answer = _client_claude_session_name._take_claude_title_answer

    # Read what a claude prompt turn carries: ``kiro_crew.acp.client_claude_turn``.
    _claude_compaction_event = _client_claude_turn._claude_compaction_event
    _settle_claude_compaction = _client_claude_turn._settle_claude_compaction
    _harness_text_notice = _client_claude_turn._harness_text_notice
    _settle_harness_compaction = _client_claude_turn._settle_harness_compaction
    _reset_harness_compaction = _client_claude_turn._reset_harness_compaction
    _claims_native_compaction = _client_claude_turn._claims_native_compaction
    _note_unhandled_session_update = _client_claude_turn._note_unhandled_session_update
    _steering_adapter_floor_met = _client_claude_turn._steering_adapter_floor_met
    _settle_background_only = _client_claude_turn._settle_background_only
