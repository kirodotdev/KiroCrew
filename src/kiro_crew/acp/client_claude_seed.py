"""Author a ``ClaudeAcpClient`` session's ``settings.local.json`` seed.

Renders the permission payload and creates, adopts, re-seeds, shares or retracts the
seed, each only while Crew can prove the file is its own.

Each function here whose first parameter is ``self`` is a ``ClaudeAcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_claude_exclusion_keeps_auto_pending``,
``_claude_inline_project_asks``, ``_claude_inline_settings``,
``_claude_local_settings_excluded``,
``_claude_project_tier_by_hold``, ``_claude_rules_past_budget``, ``_claude_settings_authored``,
``_claude_settings_claim_unrevoked``, ``_claude_settings_dir_identity``, ``_claude_settings_shared``,
``_claude_settings_written``, ``_claude_tools_withheld_reason``, ``_permission_surface_share_validated``,
``claude_mode_pinned_notice``.

Instance fields read: ``_agent``, ``_claude_config_dir``, ``_claude_credential_asks``,
``_claude_write_asks``, ``_model``, ``_permission_mode``, ``_seed_owner``,
``_session_key``, ``_work_dir``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import model_registry, pinned_fs, platform_compat
from kiro_crew.acp import seed_provenance
from kiro_crew.acp.claude_settings_sources import (
    a_source_chooses_default_mode,
    other_sources_define_available_models,
    user_models_a_family_entry_covers,
)
from kiro_crew.acp.client_claude_file_asks import _prepare_claude_write_asks
from kiro_crew.acp.client_claude_session import (
    _CLAUDE_GATE_ASK_RULES,
    _CLAUDE_MODE_PINNED_ASKS_LEFT_OUT_NOTICE,
    _CLAUDE_PINNED_MODE,
    _CLAUDE_SCHEDULER_ASK_RULES,
    _claude_carries_gate_asks,
    _claude_live_session_asks_left_out,
    _claude_seed_text,
    _prepare_claude_credential_asks,
)
from kiro_crew.acp.runtime_models import DEFAULT_MODEL
from kiro_crew.acp.session_mcp import session_mcp_deny_rules
from kiro_crew.acp.spec_tools_allowlists import claude_ask_rules, session_allowlist_spec
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS
from kiro_crew.agent_sdk.claude_worker_tools import claude_builtin_deny_rules
from kiro_crew.atomic_write import atomic_write, pinned_parent_replace_supported
from kiro_crew.security import is_sensitive_canonical_path

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")

#: Why a session whose ``settings.local.json`` path Crew refuses to touch runs
#: without Crew's MCP tools, and what the person can do (``settings_withheld_reason``).
_CLAUDE_WITHHELD_LINK = (
    "the folder's .claude/settings.local.json is a link, or points at a protected file, "
    "so Crew leaves it alone",
    "Replace it with a regular file, or work in another folder, then start a new session.",
)

#: What a session runs without when Crew's seed does not apply to it, named by every
#: log line that says so.
_CLAUDE_NO_SEED_LOSSES = (
    "Crew's availableModels allowlist, the permissions.deny rules from the agent spec, "
    "or, on a claude-agent-acp too old to take Crew's session options, the ask rules "
    "for Claude's own cron and wake-up tools"
)

#: How many times the seed's create makes its folder again after the folder vanished
#: between the folder step and the create (a sibling's teardown removed it as empty).
_SEED_CREATE_ATTEMPTS = 3


#: The ignore file the seed write puts in a ``.claude`` folder it created, and its bytes.
#: Git then ignores the seed and the ignore file, so a seed written into a checkout
#: leaves ``git status`` exactly as it was, while anything a person adds to the folder
#: stays listed. The seed has to sit in the work dir: claude-agent-acp picks a session's
#: starting permission mode and model from the settings files it reads there, and the
#: ``settings`` option's flag tier is not among them.
SEED_FOLDER_IGNORE_NAME = ".gitignore"
SEED_FOLDER_IGNORE_BYTES = b"/settings.local.json\n/.gitignore\n"


def _seed_folder_entry(folder: Path, name: str, pin: int) -> tuple[str, dict[str, int]]:
    """How to reach *name* in the pinned ``.claude`` *folder*: ``(target, dir_fd keywords)``.

    *pin* is :func:`platform_compat.pin_directory` on *folder*, which refuses a link at
    the folder's own name. Where the platform opens and renames through a directory
    descriptor (Linux, macOS) the target is the bare name under *pin*, so a folder swapped
    for a link after the pin cannot move the call. Windows has no ``dir_fd``: there the
    pin is a handle that refuses a rename or a delete of the folder and of every folder
    above it while it is open, so the path keeps naming the pinned folder and is used as
    it is, inside :func:`_seed_folder_held` when the caller keeps no pin (*pin* ``-1``).
    """
    if pin >= 0 and pinned_parent_replace_supported():
        return name, {"dir_fd": pin}
    return os.path.join(folder, name), {}


def _seed_folder_still_named(folder: Path, pin: int) -> bool:
    """Whether *folder*'s name still holds the folder *pin* is open on; no link followed."""
    try:
        named, held = os.lstat(folder), os.fstat(pin)
    except OSError:
        return False
    return (named.st_dev, named.st_ino) == (held.st_dev, held.st_ino)


@contextmanager
def _seed_folder_held(folder: Path, pin: int, refused: Callable[[], None]) -> Iterator[None]:
    """Hold *folder* still for the seed's create when the seed write keeps no pin on it.

    Nothing to do with a pin in hand (*pin* is not ``-1``): the call goes through it.
    Without one, this pins the folder for the call alone, refusing a link at its name. A
    refused pin runs *refused* and raises as the pin did.
    A Windows pin kept from the folder step to the create would refuse a sibling
    teardown's removal of its own empty folder, which the create then makes again.
    """
    if pin >= 0:
        yield
        return
    try:
        held = platform_compat.pin_directory(folder, links_only=True)
    except OSError:
        refused()
        raise
    try:
        yield
    finally:
        os.close(held)


def _write_seed_folder_ignore(folder: Path, pin: int | None = None) -> None:
    """Put the ignore file in the ``.claude`` *folder* the seed write just created.

    Created exclusively and never through a link, so nothing already at the name is
    touched; through *pin* when the caller holds one (:func:`_seed_folder_entry`). Never
    raises: without the file the seed still governs the session, and git merely lists it
    as untracked.
    """
    target: str | Path = folder / SEED_FOLDER_IGNORE_NAME
    at: dict[str, int] = {}
    if pin is not None:
        target, at = _seed_folder_entry(folder, SEED_FOLDER_IGNORE_NAME, pin)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    # Binary on Windows too, so the bytes on disk are the ones teardown compares.
    flags |= getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(target, flags, 0o644, **at)
    except OSError:
        logger.debug("left %s without an ignore file", folder, exc_info=True)
        return
    try:
        os.write(fd, SEED_FOLDER_IGNORE_BYTES)
    except OSError:
        logger.debug("could not write the ignore file in %s", folder, exc_info=True)
    finally:
        os.close(fd)


def _remove_seed_folder_ignore(folder: Path) -> bool:
    """Remove the ignore file from *folder* when it is the folder's only entry.

    Only a regular file holding exactly :data:`SEED_FOLDER_IGNORE_BYTES`: one a person
    edited, or a folder holding anything else, stays as it is. Whether it was removed.
    """
    marker = folder / SEED_FOLDER_IGNORE_NAME
    try:
        if os.listdir(folder) != [SEED_FOLDER_IGNORE_NAME]:
            return False
        found = os.lstat(marker)
        if not stat.S_ISREG(found.st_mode) or found.st_size != len(SEED_FOLDER_IGNORE_BYTES):
            return False
        if marker.read_bytes() != SEED_FOLDER_IGNORE_BYTES:
            return False
        os.unlink(marker)
    except OSError:
        return False
    return True


def _open_seed_folder(
    folder: Path, refused: Callable[[], None]
) -> tuple[int, tuple[int, int] | None]:
    """Make *folder* when it is missing and pin it: ``(pin, identity when created here)``.

    The pin is the one handle the seed write reaches the folder through
    (:func:`_seed_folder_entry`); the caller closes it. It is ``-1`` where the platform
    has no ``dir_fd``: the pin is still taken here, so a link is refused, and the write
    then takes its own, the create for the call alone (:func:`_seed_folder_held`) and
    the re-seed from its move-aside to its write. The identity is the folder's
    ``(st_dev, st_ino)`` when this call created it and ``None`` when it was already
    there, so only the session that created it removes it again
    (``_remove_folder_if_empty``). A folder made here also gets the ignore file that
    keeps the seed out of ``git status`` (``_write_seed_folder_ignore``); nothing but the
    seed is written into a folder that was already there. Raises as ``mkdir`` does when
    something other than a folder holds the name. A refused pin (a link at the name,
    which the usable check passed only because the link arrived after it; a folder that
    cannot be read; a name that keeps vanishing) runs *refused* and raises ``OSError``.
    """
    for attempt in range(1, _SEED_CREATE_ATTEMPTS + 1):
        try:
            folder.mkdir(parents=True)
            made = True
        except FileExistsError:
            if not folder.is_dir():
                raise
            made = False
        try:
            # ``links_only``: a cloud-files folder is pinned as the folder it is.
            pin = platform_compat.pin_directory(folder, links_only=True)
            break
        except OSError as exc:
            # A sibling's teardown removed the folder as empty between the two
            # steps: make it again, as this session's. A link is never retried.
            if not isinstance(exc, FileNotFoundError) or attempt == _SEED_CREATE_ATTEMPTS:
                refused()
                raise
    created: tuple[int, int] | None = None
    try:
        if made:
            # The pinned folder's own identity where a descriptor names it; Windows
            # reads the path, which the pin holds still.
            found = os.fstat(pin) if platform_compat.IS_POSIX else os.lstat(folder)
            created = (found.st_dev, found.st_ino)
            _write_seed_folder_ignore(folder, pin)
        if not pinned_parent_replace_supported():
            os.close(pin)
            pin = -1
    except BaseException:
        if pin >= 0:
            os.close(pin)
        raise
    return pin, created


def _claude_settings_usable(path: Path) -> bool:
    """Whether Crew may create *path* at all.

    ``work_dir`` is routinely a checked-out project, so this path is attacker-
    influenced: a repository can ship
    ``.claude/settings.local.json -> ~/.aws/credentials`` (or a ``.claude``
    directory that is itself a link). Crew never rewrites an existing file here,
    and reads one only for its deny rules without following a link, so the
    exposure is the CREATE: a dangling link is absent to
    ``exists()`` yet writing it materializes Crew's settings at the link's target,
    and a ``.claude`` directory that is itself a link puts the whole write
    somewhere the project does not own.

    So a symlink at either component is REFUSED rather than followed, as is a
    sensitive resolved target. That target is judged on
    :func:`security.is_sensitive_canonical_path`, as
    :func:`~kiro_crew.agent_discovery._read_agent_spec` judges agent specs: every
    caller runs this off the event loop, where that gate answers inline, so a
    resolver pool that misses its budget under load cannot refuse a healthy folder
    as if it held a link or a protected file. Refusing means exactly that: no seed.
    Nothing the user put there is read, rewritten or removed -- which is already
    true of every path, link or not.

    The residual is stated in the caller's warning rather than papered over: a
    session on a refused path runs without Crew's seed, so it gets no
    ``availableModels`` allowlist, no ``permissions.deny`` rules from
    ``disabledTools`` and, on an adapter too old to take the session options, no
    ask rules for Claude's own cron and wake-up tools.
    Replacing the link instead would close that at the cost of deleting a user's
    own configuration, which is not this seam's call to make.
    """
    for candidate in (path, path.parent):
        try:
            if candidate.is_symlink():
                return False
        except OSError:
            return False
    try:
        real = path.resolve()
    except (OSError, RuntimeError):
        # RuntimeError is pathlib's signal for a symlink LOOP, which a project
        # directory is one ``ln -s`` away from.
        return False
    return not is_sensitive_canonical_path(str(real))


def _share_settings_seed_if_identical(
    self: ClaudeAcpClient, local_settings: Path, payload: str
) -> bool:
    """Take the shared-reader state when the existing seed IS this client's payload.

    The relaxation of the one-live-holder rule for the case where refusing
    buys nothing: two sessions of the same agent in the same ``work_dir``
    render byte-identical settings, and before this state existed the
    second one fell to the leave-it-alone branch and ran with the whole
    ``mcpServers`` array withheld -- one session per project directory got
    Crew's tools, every sibling ran toolless. The hazard the live-holder
    rule guards against (re-seeding with a DIFFERENT
    ``permissions.defaultMode``, or unlinking the file out from under the
    owner) only exists when the payloads differ, so byte-equality is the
    exact boundary of the relaxation. Both halves are required:

    * :func:`seed_provenance.share` -- Crew's durable record names
      exactly *payload*'s bytes, checked ignoring the live holder. This is
      the provenance half: the file is Crew's own seed, not a user file
      that merely looks right.
    * :meth:`_settings_path_holds` -- the file on disk still holds those
      bytes. The record alone can describe a file a user has since
      replaced, and a replacement is theirs whatever it contains.

    A differing payload -- another agent spec, another permission mode,
    another allowlist -- fails the digest half and is refused exactly as
    before.

    The state taken is deliberately NOT ownership: no live claim is made,
    ``_claude_settings_written`` stays ``None`` and
    ``_claude_settings_authored`` stays ``False``, so this client's
    teardown neither unlinks a file the owning session is still running
    against nor pops that owner's live slot. What the sharer DOES take is a
    live registration in :func:`seed_provenance.share` -- taken BEFORE the
    byte checks, so the owner's teardown can never validate-race it -- and
    that registration is what pins the file's future: while any sharer is
    registered, the owner's teardown leaves the file in place and
    :func:`seed_provenance.claim` refuses new adoptions, so no Crew session
    can put different permission bytes at a path this session already
    delivered its MCP array against. The durable registration is withdrawn
    off-loop by ``_discard_claude_settings_seed``; ``_reset_state`` then drops
    only its in-memory half. ``_permission_surface_share_validated`` alone
    feeds the sharer half of :attr:`_permission_surface_governed`; every
    validation clears it on entry, and only full success re-earns it for the
    current bytes rather than the lease lifetime.
    """
    self._permission_surface_share_validated = False
    encoded = payload.encode("utf-8")
    owner = getattr(self, "_seed_owner", "")
    # The lease-take and its validation run under the settle lock, so they
    # are atomic against an owner teardown's move/restore transaction:
    # either this validation happens before the move (and the registration
    # it takes pins the teardown's post-move barrier), or after the whole
    # transaction settled (and the disk check sees its outcome -- the
    # restored seed, a preserved user replacement, or an empty name --
    # never the manufactured vacancy in the middle, where a racing
    # replacement could slip under an already-granted lease).
    with seed_provenance.SETTLE_LOCK:
        # Register FIRST, validate second (see seed_provenance.share): either the
        # owner's teardown sees this registration and keeps the file, or it beat
        # the registration and the disk check below fails on the unlinked path.
        if not seed_provenance.share(local_settings, payload, owner):
            return False
        if not self._settings_path_holds(
            local_settings, (len(encoded), hashlib.sha256(encoded).hexdigest())
        ):
            # Withdraw only a registration THIS validation created, mirroring
            # share()'s own rule: a sharer re-validating on a later pass keeps
            # the lease its original validation earned -- that lease is what
            # pins the file its already-delivered MCP array runs against.
            if not getattr(self, "_claude_settings_shared", False):
                if not self._withdraw_shared_reader_lease(local_settings, owner):
                    # The durable withdrawal failed, but this client never
                    # became a sharer -- its validation failed right here, so
                    # no delivered MCP array depends on the file. unshare()'s
                    # retain-on-refusal rule exists for REAL sharers; kept
                    # here it would pin the owner's seed behind a phantom
                    # lease for the process lifetime (teardown skips
                    # withdrawal when the shared flag is off). Drop the
                    # in-memory half unconditionally; the durable holder
                    # entry self-heals through process-liveness reclaim.
                    seed_provenance.unshare_local(local_settings, owner)
            return False
        self._claude_settings_shared = True
        self._permission_surface_share_validated = True
    logger.info(
        "%s already holds exactly the settings seed this session would have written "
        "(a sibling Crew session in this work dir owns it); treating the permission "
        "surface as governed for this session too, without rewriting the file.",
        local_settings,
    )
    return True


def _share_sibling_settings_seed(self: ClaudeAcpClient, local_settings: Path, payload: str) -> bool:
    """Share a sibling's seed that governs this session and runs its model.

    Only the model half (``availableModels``, ``model``) may differ from
    *payload*. It grants no permission, and :meth:`_apply_startup_model` pushes
    this session's model live -- a push the adapter accepts only for an
    ``availableModels`` entry. So the seed must list the model this session runs (its
    adopted substitute, else its pin), name none when this session runs neither, or,
    when neither carries ``availableModels``, leave the adapter on its own list, where
    the push is accepted. Its bytes are read only as the durable record's, and the
    share then validates exactly those bytes.
    """
    if self._share_settings_seed_if_identical(local_settings, payload):
        return True
    raw = self._settings_path_bytes(
        local_settings, seed_provenance.recorded_durable(local_settings)
    )
    if raw is None:
        return False
    try:
        seed_payload = raw.decode("utf-8")
        seed = json.loads(seed_payload)
    except ValueError:
        return False
    if not isinstance(seed, dict):
        return False
    own = json.loads(payload)
    # The model this session runs: an adopted substitute, else the pin it pushes
    # live, on the spelling the push sends.
    pin = own.get("model")
    if pin is None and self._model and self._model != DEFAULT_MODEL:
        pin = model_registry.resolve_wire_model_id(self._model, self._model_registry_namespace)
    offered = seed.get("availableModels")
    if pin is None:
        # Pushing nothing, this session would start on a substitute the seed names.
        runs_own_model = "model" not in seed
    elif offered is None and "availableModels" not in own:
        # Neither seed carries a list, so the adapter offers its own advertised
        # list and accepts the live push of this session's model.
        runs_own_model = True
    else:
        runs_own_model = isinstance(offered, list) and pin in offered
    same_permissions = all(
        seed.get(key) == own.get(key)
        for key in seed.keys() | own.keys()
        if key not in ("availableModels", "model")
    )
    if not (runs_own_model and same_permissions):
        return False
    return self._share_settings_seed_if_identical(local_settings, seed_payload)


def _retract_reseed(
    self: ClaudeAcpClient,
    local_settings: Path,
    payload: str,
    reseed_aside: "tuple[Path, tuple[int, int]]",
) -> None:
    """Undo a re-seed whose grant did not become durable.

    Takes back the just-written *payload* file -- and ONLY that file, via the
    same inode-pinned capture the write path uses, so a replacement that
    raced into the pathname is detected and preserved -- then puts the
    moved-aside prior bytes back without clobbering whatever else may hold
    the name. The prior bytes are the ones the durable record still names
    (the record for *payload* publishes only once its persist lands), so the
    path returns to exactly the recognized, repairable state it was in
    before the write: for a riding sharer, the very bytes it validated.
    """
    encoded = payload.encode("utf-8")
    taken = self._claim_pathname_if_ours(
        local_settings, (len(encoded), hashlib.sha256(encoded).hexdigest())
    )
    if taken is not None:
        with suppress(OSError):
            pinned_fs.unlink_verified_by_name(local_settings.parent, taken[0].name, taken[1])
    self._restore_aside_without_clobber(reseed_aside[0], local_settings, reseed_aside[1])


def _log_declined_share(self: ClaudeAcpClient, local_settings: Path) -> None:
    """Log that an existing settings file was left authoritative."""
    logger.info(
        "%s already exists and %s; leaving it as it is. This session therefore runs without %s.",
        local_settings,
        self._foreign_settings_owner(local_settings),
        _CLAUDE_NO_SEED_LOSSES,
    )


def _render_claude_settings_payload(self: ClaudeAcpClient) -> str:
    """The exact ``settings.local.json`` payload this session would write.

    Pure reads, no side effects on the path -- split out of
    :meth:`_write_claude_local_settings` so the seed path can render the
    payload BEFORE deciding whether to write it: the shared-reader check
    compares these bytes against a sibling's live seed, and the write
    branches then publish the same string. Blocking (reads the agent
    spec); it runs on the same off-loop path as the writer.
    """
    data: dict[str, Any] = {}
    perms: dict[str, Any] = {}
    if self._permission_mode:
        perms["defaultMode"] = self._permission_mode
    elif not a_source_chooses_default_mode(
        Path(self._work_dir), config_dir=self._claude_config_dir
    ):
        # With no file naming a mode, claude-agent-acp 0.101.0 and later start the
        # session in ``auto``, where Claude's classifier decides every call no ask rule
        # below names (an MCP call, for one) without asking Crew's gate. The asking mode
        # keeps the start the adapter had before.
        perms["defaultMode"] = _CLAUDE_PINNED_MODE
    # Same resolution as the wire array: a project-only agent's disabledTools
    # are a restriction, and resolving only the user level would drop them. A
    # crewmate's worker reads its own per-session spec, keyed by the session.
    from kiro_crew.acp.session_mcp_crewmate import crewmate_worker_deny_rules

    deny_rules = crewmate_worker_deny_rules(
        self._agent,
        work_dir=self._work_dir,
        session_key=self._session_key or "",
        backend=self.backend,
    )
    if deny_rules is None:
        deny_rules = session_mcp_deny_rules(self._agent, work_dir=self._work_dir)
        # And each Claude Code built-in the spec's excludedTools names (@builtin/Workflow).
        if self._agent:
            spec = session_allowlist_spec(self._agent, self._work_dir)
            deny_rules = [*deny_rules, *claude_builtin_deny_rules(spec)]
    if deny_rules:
        perms["deny"] = list(deny_rules)
    # The spec's `toolsSettings` shell and write allowlists are refused at Crew's
    # gate, which sees only a call claude asks about; these rules make the shell and
    # the file-write tools ask while either is set (`spec_tools_allowlists`).
    ask_rules: list[str] = []
    if self.backend in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS and self._agent:
        ask_rules = list(claude_ask_rules(session_allowlist_spec(self._agent, self._work_dir)))
    # Every seed also makes Claude's own scheduler tools ask, after the toolsSettings
    # rules so those keep their order.
    ask_rules.extend(rule for rule in _CLAUDE_SCHEDULER_ASK_RULES if rule not in ask_rules)
    # And Claude's own sub-agent tool while the spawn policy would refuse it: it asks
    # nothing by itself, so without this the gate's spawn check never sees it.
    from kiro_crew.acp.claude_spawn_asks import claude_spawn_ask_rules

    ask_rules.extend(
        rule
        for rule in claude_spawn_ask_rules(
            getattr(self, "_session_key", "") or "", self._agent or "", with_profile=False
        )
        if rule not in ask_rules
    )
    # Then the shell, file-write and web-fetch asks, so an allow rule or a mode in the
    # user's or the project's Claude settings cannot run those calls past Crew's gate.
    if _claude_carries_gate_asks(self):
        ask_rules.extend(rule for rule in _CLAUDE_GATE_ASK_RULES if rule not in ask_rules)
    # And the credential-path asks, built off the loop as the seed starts
    # (_seed_session_settings): a file-tool call on one of those paths then reaches
    # the sensitive-path floor at Crew's gate in every permission mode.
    credential_asks = getattr(self, "_claude_credential_asks", ())
    ask_rules.extend(rule for rule in credential_asks if rule not in ask_rules)
    # Then the write-protected asks, built the same way: a file edit of one of Crew's
    # static write-protected rows then reaches the write floor in every mode.
    write_asks = getattr(self, "_claude_write_asks", ())
    present = set(ask_rules)
    ask_rules.extend(rule for rule in write_asks if rule not in present)
    perms["ask"] = ask_rules
    data["permissions"] = perms
    # Namespace-keyed (claude_code here), the registry index this backend's ids
    # live in — see _model_registry_namespace. Provider-ONLY: the ids the
    # backend actually advertised (cached from a prior session/new), so the seed
    # reflects what the account is served and a served-but-unregistered model
    # gets its real window. A cold cache returns nothing rather than falling
    # back to the static registry. ``availableModels`` needs a warm cache and is
    # written only when another settings source already defines one: a specific
    # id in Crew's list would disable that family's alias wildcard (haiku would
    # resolve to an older model).
    #
    # A session's pinned model is NOT written as ``model``. Claude Code reads a
    # settings ``model`` as a pin and folds that model's whole family into one
    # alias row, so a session pinned to Opus 4.8 is offered one ``opus`` row and
    # no Opus 5 or Opus 5.5; Crew would then cache that short list as what the
    # account is served. The pin reaches the session over
    # ``session/set_config_option`` instead (``_apply_startup_model``), which
    # narrows nothing. The one ``model`` this payload carries is a substitute the
    # backend itself named, below.
    allowlist = model_registry.seed_available_models(self._model_registry_namespace)
    if allowlist:
        if other_sources_define_available_models(
            Path(self._work_dir), config_dir=self._claude_config_dir
        ):
            # The adapter gives each literal entry one picker row, while the CLI
            # also allows the newer models a version prefix covers. Naming the
            # ones the user's own settings route keeps the two pickers equal.
            covered = user_models_a_family_entry_covers(config_dir=self._claude_config_dir)
            data["availableModels"] = [*allowlist, *(m for m in covered if m not in allowlist)]
        else:
            logger.info(
                "advertised-model cache is warm but no settings file Crew checks defines "
                "availableModels; the settings payload for %s omits availableModels "
                "so family aliases keep resolving to their current model.",
                self._claude_local_settings_path(),
            )
    else:
        # Cold advertised-model cache -- the first session on this install,
        # before any session/new has been captured. Both model keys are
        # OMITTED rather than filled from the static registry, and that is the
        # fix, not a degradation: the adapter merges availableModels
        # union+dedup across settings sources, so a partial list here replaces
        # a correct provider-derived one with a stale one, and a model id that
        # matches nothing in it resolves to the base window. Writing neither
        # key leaves the adapter on its own provider list, which already
        # carries the versioned [1m] ids. This session's capture then warms the
        # cache, and the post-capture re-seed writes ``availableModels`` when
        # another settings source defines one.
        logger.info(
            "advertised-model cache is cold; the settings payload for %s omits "
            "availableModels so claude-agent-acp resolves the model from its own "
            "provider list. The re-seed after this session's model capture writes "
            "availableModels when another settings source defines one.",
            self._claude_local_settings_path(),
        )
        # The names the user's own settings cover come from no cache. Under the
        # adapter's union they only add rows to a list another file defines.
        if other_sources_define_available_models(
            Path(self._work_dir), config_dir=self._claude_config_dir
        ):
            covered = user_models_a_family_entry_covers(config_dir=self._claude_config_dir)
            if covered:
                data["availableModels"] = covered
    # The one model ever written: the one the backend itself named in a
    # substitution advisory, so it is served. Left out, the user's own settings
    # keep naming the restricted model the retry is meant to replace, and
    # session/new refuses it again.
    adopted = getattr(self, "_adopted_substitute_model", None)
    if adopted and self._model == adopted:
        data["model"] = adopted
    return _claude_seed_text(data)


def _substitution_retry_model(self: ClaudeAcpClient, substitute: str) -> str:
    """The model a substitution retry's seed names: the session's pin when served, else *substitute*.

    The seed carries no pinned ``model``, so ``session/new`` starts on the user's
    inherited default, and a policy that restricts that default answers with an
    advisory naming *substitute*. A pin the backend advertised is served (the
    adapter's advertised list already applies the policy allowlist), so the retry
    names the pin on the spelling the push sends, and the session keeps it. A pin
    not advertised, no pin, or a cold cache (nothing to check against) adopts
    *substitute*, the model the backend itself said it serves.

    A pin the seed already names (adopted in this start or an earlier one) and the
    backend refused again is not named twice, whatever the advertised list still
    says: that list can be older than the policy that now refuses it, so
    *substitute* is named instead. The result equals the adopted model only when
    the backend refused *substitute* itself, which no retry can fix.
    """
    if not self._model or self._model == DEFAULT_MODEL:
        return substitute
    namespace = self._model_registry_namespace
    pin = model_registry.resolve_wire_model_id(self._model, namespace)
    adopted = getattr(self, "_adopted_substitute_model", None)
    if adopted and adopted in (self._model, pin):
        return substitute
    return pin if pin in model_registry.advertised_models(namespace) else substitute


def _write_claude_local_settings(self: ClaudeAcpClient) -> None:
    """Seed ``<work_dir>/.claude/settings.local.json`` for this session.

    The highest-precedence project settings source the claude-agent-acp
    adapter reads, and the only channel for the things Crew has to control:

    1. ``permissions.defaultMode`` (``self._permission_mode``). The adapter
       short-circuits its ``canUseTool`` callback for ``bypassPermissions``,
       and in ``auto`` a call Claude's classifier approves asks nothing (it
       gets an after-the-fact SEL row, ``_maybe_audit_unasked_tool_call``);
       otherwise tool decisions reach the host as
       ``session/request_permission``, which is what puts a claude session
       under the same gate kiro-cli sessions run under.
       Omitted when no mode was requested: the user's own settings then name
       the starting mode. With ``KIROCREW_CC_PIN_INHERITED_MODE`` on,
       :meth:`_pin_claude_starting_mode` moves an ``auto`` or
       ``bypassPermissions`` start of a session that carries Crew's tools to
       ``default``. An ``auto`` written here does not start the session in
       ``auto``: the Claude Agent SDK drops it from this tier, and
       :meth:`_apply_claude_requested_mode` applies it after the pin and the
       startup model instead.
    2. ``permissions.deny``, from
       :func:`~kiro_crew.acp.session_mcp.session_mcp_deny_rules`: the agent
       spec's ``disabledTools`` cannot ride along in the ``mcpServers`` array,
       and silently dropping a restriction while forwarding the server it
       narrows would widen the tool surface; and from
       :func:`~kiro_crew.agent_sdk.claude_worker_tools.claude_builtin_deny_rules`,
       one bare rule per Claude Code built-in the spec's ``excludedTools``
       names (``@builtin/Workflow``). ``permissions.ask`` carries
       :data:`_CLAUDE_SCHEDULER_ASK_RULES`, so Claude Code's own cron and
       wake-up calls reach the host as ``session/request_permission``, its
       sub-agent tool while the policy would refuse it (``claude_spawn_asks``), and the
       credential-path and write-protected asks, so a file-tool call on a
       credential path, or a file edit of a write-protected row, does too.
    3. The resolved ``model`` once the backend has actually advertised a list,
       and ``availableModels`` only when, in addition, another settings source
       (user, project or managed) defines ``availableModels``. The adapter
       merges ``availableModels`` union+dedup across every settings source, so a
       user ``~/.claude`` carrying ``['opus','sonnet']`` is enough to collapse a
       versioned ``[1m]`` id (1M-token window) back to 200K -- and a
       registry-derived list seeded here does exactly the same thing to any
       model the registry has not caught up on. So on a cold advertised-model
       cache both keys are omitted (the adapter's own provider list is
       already right), apart from the names the user's own settings cover,
       and the re-seed after this session's capture fills them
       in. With a warm cache and no other source defining a list, only
       ``model`` is written: a specific id in Crew's list disables that
       family's alias wildcard, and a ``model`` key does not. See
       :func:`~kiro_crew.acp.claude_settings_sources.other_sources_define_available_models`
       and :func:`~kiro_crew.model_registry.seed_available_models`.

    **Crew touches only the file it owns.** Ownership is not the path -- a
    path under a checked-out repository is not Crew's to claim -- it is having
    CREATED the file (``_claude_settings_authored``, or the durable record in
    :mod:`kiro_crew.acp.seed_provenance` for a seed an earlier session left
    behind) AND the bytes on disk still being the ones Crew wrote. Both hold:
    overwrite by STAGE AND RENAME, which is what lets the model-substitution
    re-seed change the resolved model instead of re-sending byte-identical
    params and taking the same advisory again, without a partial write ever
    being observable at the path. Either fails: leave the path entirely alone.
    Absent: create with ``O_EXCL``, so a sibling session racing the same
    ``work_dir`` loses the create rather than clobbering the winner.

    The durable half is what makes the ownership test survive the process. A
    session killed before ``_reset_state`` leaves its seed on disk, and with a
    session-scoped test only, every later session read that orphan as a
    stranger's file and refused to touch it -- so the stale allowlist, stale
    ``model`` and stale ``permissions.defaultMode`` became permanent, and no
    amount of re-running Crew could repair them. Recognizing the orphan by
    digest lets it be re-seeded (or removed on reset) while a genuinely
    user-authored file is still left exactly as it was.

    That is what keeps this seam out of a user's project state: nothing here
    reads, merges into, rewrites or deletes a file Crew did not author, so
    there is no snapshot to take, no ownership to arbitrate between two
    sessions sharing a ``work_dir``, and no restore write on the teardown
    path.

    The cost is stated rather than hidden: a project that already carries its
    own ``settings.local.json`` gets NO seed. When Crew cannot leave that file
    out and carry its settings inline instead
    (:meth:`_exclude_foreign_local_settings`), that session runs without the
    ``availableModels`` allowlist, without the ``permissions.deny`` rules
    derived from ``disabledTools`` and, on an adapter too old to take the
    session options, without the ask rules for Claude's own cron and wake-up
    tools, and an inherited ``bypassPermissions``
    there is not stripped. Those tool calls still reach the host gate unless
    the user's own file pre-approves them, which is the same disclosed
    boundary the inherited-``~/.claude`` gap already documents. Preserving
    such a file and restoring it afterwards is tracked separately; doing it
    here means reading and rewriting a path a checked-out repository controls.

    Blocking (writes a file); callers run it off the loop.
    """
    local_settings = self._claude_local_settings_path()
    # Re-decided on every run; only the foreign-file branch below sets it.
    self._claude_local_settings_excluded = False
    self._claude_exclusion_keeps_auto_pending = False
    self._claude_project_tier_by_hold = False
    self._claude_inline_settings = None
    self._claude_inline_project_asks = frozenset()
    self.claude_mode_pinned_notice = (
        _CLAUDE_MODE_PINNED_ASKS_LEFT_OUT_NOTICE if _claude_live_session_asks_left_out(self) else ""
    )
    self._claude_tools_withheld_reason = None
    self._claude_rules_past_budget = False
    if not _claude_settings_usable(local_settings):
        # A symlink, or a sensitive resolved target: creating the file would
        # follow the link and write Crew's settings through it. Left entirely
        # alone, which costs this session the seed -- say what that costs
        # rather than degrade quietly.
        logger.warning(
            "%s is a symlink or resolves to a sensitive path; leaving it untouched, so "
            "this session runs without %s. Remove the link to restore the "
            "session-scoped settings.",
            local_settings,
            _CLAUDE_NO_SEED_LOSSES,
        )
        self._claude_tools_withheld_reason = _CLAUDE_WITHHELD_LINK
        self._permission_surface_share_validated = False
        self._invalidate_session_mcp_projection()
        return
    authored = getattr(self, "_claude_settings_authored", False)
    if authored and not local_settings.exists():
        # Crew created it and something removed it. The path is free again, so
        # fall through to the create branch rather than claiming a file that
        # is not there.
        authored = False
        self._claude_settings_authored = False
        self._claude_settings_written = None
        self._invalidate_session_mcp_projection()
    if authored and not self._claude_settings_is_still_ours():
        # Created by Crew, but the bytes are not Crew's: a user replaced
        # the file atomically after the create. That file is theirs -- drop the
        # claim so reset never deletes it either.
        logger.info(
            "%s was replaced after Crew created it; leaving the replacement in place and "
            "dropping Crew's claim on it. This session therefore runs without %s.",
            local_settings,
            _CLAUDE_NO_SEED_LOSSES,
        )
        # The file is now foreign; drop the projection unconditionally.
        self._invalidate_session_mcp_projection()
        # Try the whole-record revoke first (correct when nothing else holds it).
        if seed_provenance.forget(local_settings, self._seed_owner):
            self._claude_settings_authored = False
            self._claude_settings_written = None
            return
        # forget fails closed while a live sibling sharer holds the record
        # (require_unheld). Hand back only THIS owner's claim: release drops the
        # owner holder and its in-memory _LIVE slot even while the sharer lease
        # remains, so the owner claim is not leaked for the process lifetime --
        # which would wedge every later session on this work_dir
        # (held_by_another / claim refuse it) and, once the pathname is vacant,
        # run each with mcpServers withheld.
        if seed_provenance.release(local_settings, self._seed_owner):
            self._claude_settings_authored = False
            self._claude_settings_written = None
            return
        # Neither hand-back reached the sidecar. The file is the user's by
        # OBSERVATION, so authorship -- the half _permission_surface_governed
        # reads -- drops here regardless: retaining it delivered the mcpServers
        # array under a permission file whose permissions.allow never reaches
        # session/request_permission. What is still owed is the durable owner
        # holder, and that rides its own flag for teardown to retry.
        logger.warning(
            "could not durably hand back Crew's claim on %s; dropping Crew's authorship "
            "of the replaced file now and retrying the hand-back at teardown",
            local_settings,
        )
        self._claude_settings_authored = False
        self._claude_settings_written = None
        self._claude_settings_claim_unrevoked = True
        return
    # Rendered BEFORE the ownership decision below, because the decision now
    # depends on it: a sibling's live seed that holds exactly these bytes is
    # shareable, and only the payload says whether the bytes match. Pure
    # reads, so rendering ahead of a branch that may not write costs nothing.
    payload = self._render_claude_settings_payload()
    # Set only when the live slot was taken from an ORPHAN below, so the write
    # failure handler knows whether it owes a release().
    adopted = False
    if not authored and local_settings.exists():
        # The claim is part of the DECISION, not bookkeeping after it: ownership
        # is read at a moment, so two clients starting together can both see the
        # same orphan as adoptable. Only the one that wins the live slot rewrites
        # it; the loser falls to the leave-it-alone branch below rather than
        # writing its own permission mode over a session that is already using
        # the file. The SAME fingerprint feeds the byte check and the claim, so
        # the digest the claim revalidates against the durable entry is the one
        # this client actually verified on disk -- not a second read that could
        # disagree with the first.
        adoption_fingerprint = self._expected_settings_fingerprint()
        if self._settings_path_holds(
            local_settings, adoption_fingerprint
        ) and seed_provenance.claim(
            local_settings, self._seed_owner, expect_digest=adoption_fingerprint
        ):
            # Crew's OWN seed, orphaned: a previous session (or an older Crew)
            # wrote exactly these bytes and never got to clean up -- a kill -9,
            # a crash, an app replacement. Adopt it and fall through to the
            # staged re-seed. Adoption is earned by the digest, not by the
            # path: the durable record alone proves nothing, so a user's own
            # file (or Crew's file after a user edit) still takes the
            # leave-it-alone branch below.
            #
            # This is also the only way a stale permissions.defaultMode gets
            # cleaned up. Left in place, such a file is frozen and the
            # adapter keeps reading it, so an inherited bypassPermissions
            # outlives its session indefinitely; re-seeding overwrites the mode
            # with THIS session's.
            logger.info(
                "%s holds a settings seed Crew wrote in an earlier session; re-seeding it "
                "for this session instead of leaving stale model and permission settings "
                "in place.",
                local_settings,
            )
            # LOCAL only. The instance flag is what reset reads to decide
            # whether to DELETE this path, and the durable record is what a
            # later session reads to decide whether to adopt it, so neither
            # moves until the re-seed below has actually landed: a claim taken
            # here and a write that then failed would leave reset deleting a
            # file whose bytes Crew never wrote. The live slot IS taken already
            # -- ``claim`` above is the race arbiter and has to be -- so the
            # write is wrapped below to hand it back if it does not land.
            authored = True
            adopted = True
        else:
            # Someone else's file: either the user's own project settings, or a
            # live sibling session's seed (``work_dir`` is caller-supplied and
            # every keyless client shares one default) -- including a sibling that
            # won the same orphan a moment ago. When that sibling's seed carries
            # this session's permissions and lets it run its own model, the surface
            # already governs this session and is shared rather than refused --
            # without a write, a claim, or any right to remove it later.
            shared = self._share_sibling_settings_seed(local_settings, payload)
            self._invalidate_session_mcp_projection()
            if shared:
                return
            # Crew authors none of the rest, so it touches none of them. The
            # session can still carry Crew's settings inline and leave the
            # file out; when it cannot, it runs without them and says so.
            if not self._exclude_foreign_local_settings(local_settings, payload):
                self._log_declined_share(local_settings)
            return

    # An adoption already holds the path's live slot, because ``claim`` above
    # has to be the race arbiter -- it cannot be deferred until after a
    # successful write without letting two clients both decide the same orphan
    # is theirs. So if the write does NOT land, the slot has to go back: a claim
    # kept by a client that wrote nothing makes the orphan permanently
    # unadoptable for the rest of the process (``recorded`` reports it as a live
    # session's file), and an orphan that cannot be adopted cannot be repaired
    # or deleted -- so a stale ``bypassPermissions`` in it would simply stay.
    # BaseException, not Exception: a CancelledError or a KeyboardInterrupt
    # through here wedges the slot exactly the same way. The record is left
    # alone (``release``, not ``forget``): it is what keeps the path adoptable.
    # The re-seed moves Crew's current file aside before overwriting, so this
    # holds it for the ``except`` to restore if the write does not land.
    reseed_aside: tuple[Path, tuple[int, int]] | None = None
    # The ONE handle on ``.claude`` that the move-aside, the re-seed and the create
    # below all go through, so a folder swapped for a link after the usable check
    # above cannot send any of them somewhere else (``_seed_folder_entry``). ``-1``
    # after the folder step where there is no ``dir_fd``: the write pins the folder
    # again when it starts, and a link at the name is refused there.
    seed_dir = -1

    def pin_refused() -> None:
        # Nothing was written. A sharer's validation must not carry in from entry, as
        # at the declines below. A link at the name, or nothing there (read with no
        # link followed), means the settings a session reads are not Crew's seed: drop
        # authorship as the replaced-seed branches do, and leave the durable holder
        # for teardown to hand back. A file or a folder at the name keeps it.
        changed = getattr(self, "_permission_surface_share_validated", False)
        self._permission_surface_share_validated = False
        folder = local_settings.parent
        if getattr(self, "_claude_settings_authored", False) and (
            platform_compat.is_link_or_junction(folder) or not os.path.lexists(folder)
        ):
            self._claude_settings_authored = False
            self._claude_settings_written = None
            self._claude_settings_claim_unrevoked = changed = True
        if changed:
            self._invalidate_session_mcp_projection()

    try:
        # The teardown removes the folder this session created once it is empty,
        # so a session leaves no ``.claude`` entry in a folder that had none.
        seed_dir, created = _open_seed_folder(local_settings.parent, pin_refused)
        if created is not None:
            self._claude_settings_dir_identity = created
        # BYTES on both branches, never text mode: Python's text layer rewrites
        # "\n" to "\r\n" on Windows, which would make the file on disk LARGER than
        # the payload and different from the bytes this session records. The
        # ownership check compares exact bytes, so that translation would make every
        # Windows session read as "not ours" -- the re-seed would decline, reset
        # would never remove its own file, and the MCP array would be withheld.
        # 0o600 either way.
        if authored:
            # The prior payload this session wrote (None on the adoption
            # path). Both sharer barriers below compare the whole payload
            # against it, so it is read once, up front.
            written = getattr(self, "_claude_settings_written", None)
            # A live sharer was delivered its MCP array under this file's
            # exact bytes. Any digest-changing re-seed is declined while a
            # sharer holds the file: ``seed_provenance._persist`` refuses it
            # anyway (it holds only the digest, so it cannot tell a model-key
            # refresh from a permissions change), so decline before the write
            # rather than write-then-retract. Model keys and spec edits are
            # picked up once no sibling is reading the file.
            if seed_provenance.has_sharers(local_settings):
                if written is not None and written != payload:
                    logger.info(
                        "%s is shared by a live sibling session; keeping the file the "
                        "sharer validated rather than re-seeding it. Model keys and any "
                        "spec change are picked up once no sibling is reading this file.",
                        local_settings,
                    )
                    return
            # The re-seed of a file Crew owns, STAGED AND RENAMED rather than
            # truncated in place. O_TRUNC destroyed the recorded bytes before the
            # new ones landed, so a write that failed part-way (ENOSPC, EIO, a
            # kill between truncate and write) left the adapter reading a
            # truncated settings file AND a durable record whose digest matched
            # nothing on disk -- unclaimable by every later session, which is the
            # exact failure this module exists to remove. A temp + rename leaves
            # the old, still-recorded bytes intact on failure, so the path is
            # adopted again next time. The rename replaces a link at the leaf
            # rather than refusing it (no O_NOFOLLOW to pass), which costs
            # nothing here: this branch is reached only for a path whose bytes
            # just matched Crew's record, i.e. one
            # _claude_settings_is_still_ours() read as a REGULAR file a moment
            # ago.
            #
            # INODE-PINNED: the ownership check above and this overwrite act on
            # the same PATHNAME, and a user who atomically replaced the file in
            # the gap would have their settings clobbered by the rename. Moving
            # Crew's current file aside captures it in one atomic step; the write
            # only proceeds when the MOVED inode is still Crew's, so a replacement
            # that raced in is detected and left in place instead.
            if seed_dir < 0:
                # No ``dir_fd``: ONE pin from the move-aside to the write, so no other
                # folder can take the name between the two. The folder holds the
                # seed, so no sibling teardown is waiting to remove it as empty.
                try:
                    seed_dir = platform_compat.pin_directory(local_settings.parent, links_only=True)
                except OSError:
                    pin_refused()
                    raise
            reseed_aside = self._claim_pathname_if_ours(
                local_settings, self._expected_settings_fingerprint(), parent_fd=seed_dir
            )
            if reseed_aside is None:
                logger.info(
                    "%s was replaced just before the re-seed; leaving it in place and "
                    "dropping Crew's claim rather than clobbering it. This session runs "
                    "without %s.",
                    local_settings,
                    _CLAUDE_NO_SEED_LOSSES,
                )
                # Adopted this session -> only the live slot is ours to hand back;
                # a file Crew already owned but that is now the user's -> forget the
                # durable record too, exactly as the replaced-after-create branch does.
                if adopted:
                    if not seed_provenance.release(local_settings, self._seed_owner):
                        logger.warning(
                            "could not durably release Crew's adopted claim on %s; "
                            "retaining it until a later retry or process exit",
                            local_settings,
                        )
                else:
                    if not seed_provenance.forget(local_settings, self._seed_owner):
                        # Same exit as the replaced-after-create branch: the file is
                        # observably the user's, so authorship drops now and only
                        # the un-revoked durable holder is carried for teardown.
                        logger.warning(
                            "could not durably forget Crew's settings seed at %s; dropping "
                            "Crew's authorship of the replaced file now and retrying the "
                            "hand-back at teardown",
                            local_settings,
                        )
                        self._claude_settings_claim_unrevoked = True
                self._claude_settings_authored = False
                self._claude_settings_written = None
                self._invalidate_session_mcp_projection()
                return
            atomic_write(
                local_settings,
                payload.encode("utf-8"),
                mode=0o600,
                parent_dir_fd=seed_dir if pinned_parent_replace_supported() else None,
            )
            # Re-checked AFTER the write, because registration races it: a
            # sharer arriving between the pre-write probes and the
            # atomic_write validated the OLD bytes. An ADOPTION stands down
            # for any sharer (claim() refused adoption while sharers
            # existed, so whoever is here arrived inside the window). An
            # owner's re-seed stands down for ANY digest change (model keys
            # or permissions): ``_persist`` refuses it under a live sharer,
            # so a rider re-seed cannot land -- restore the bytes the sharer
            # validated. Sound against a sharer arriving AFTER the write too:
            # the new bytes do not match the still-prior record, so share()
            # declines until record() publishes -- there is no third
            # interleaving.
            if seed_provenance.has_sharers(local_settings) and (
                adopted or written is None or written != payload
            ):
                self._retract_reseed(local_settings, payload, reseed_aside)
                reseed_aside = None
                if adopted:
                    logger.info(
                        "%s gained a live sharer while this session was adopting it; "
                        "restoring the seed it validated and standing down. This session "
                        "runs without %s.",
                        local_settings,
                        _CLAUDE_NO_SEED_LOSSES,
                    )
                    if not seed_provenance.release(local_settings, self._seed_owner):
                        logger.warning(
                            "could not durably release Crew's adopted claim on %s; "
                            "retaining it until a later retry or process exit",
                            local_settings,
                        )
                else:
                    # The owner keeps its live slot and its prior written
                    # payload: the restored file is still its own seed.
                    logger.info(
                        "%s gained a live sharer while a re-seed was in flight; "
                        "restoring the bytes that sharer validated. Model keys and any "
                        "spec change are picked up once no sibling is reading this file.",
                        local_settings,
                    )
                return
            # The moved old seed is deliberately KEPT until the durable record
            # for the new bytes lands below: a failing sidecar persist then has
            # the still-recorded prior bytes to put back, instead of leaving an
            # unrecorded file nothing on the host can repair.
        else:
            # Authorship of a vacant pathname is serialized against BOTH
            # live registries. A LIVE OWNER first: a sibling recreating a
            # vanished seed would have record() displace that owner's
            # slot, and the sibling's teardown would then remove a file
            # the owner still governs.
            if seed_provenance.held_by_another(local_settings, self._seed_owner):
                logger.info(
                    "%s is held by a live sibling session; declining to recreate "
                    "the seed under its claim.",
                    local_settings,
                )
                self._permission_surface_share_validated = False
                self._invalidate_session_mcp_projection()
                return
            # Then the sharer registry: a registered reader validated the
            # RECORDED bytes,
            # so a session whose payload differs may not take the vacant
            # pathname -- it would put its own permission mode under a
            # sibling's governed surface. Byte-identical re-creation stays
            # allowed: that is a sharer repairing its own vanished seed.
            if seed_provenance.has_sharers(local_settings):
                rec = seed_provenance.recorded_durable(local_settings)
                if rec is None or rec != (
                    len(payload.encode("utf-8")),
                    hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                ):
                    self._log_declined_share(local_settings)
                    self._permission_surface_share_validated = False
                    self._invalidate_session_mcp_projection()
                    return
            # O_EXCL on the create is the whole ownership claim: if a sibling
            # session (or the user) created the file between the check above and
            # here, this raises rather than clobbering it. That is why the create
            # keeps a direct open instead of joining the branch above --
            # atomic_write publishes with a rename, which replaces whatever is at
            # the name and so cannot arbitrate a create race at all.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                for attempt in range(1, _SEED_CREATE_ATTEMPTS + 1):
                    target, at = _seed_folder_entry(
                        local_settings.parent, local_settings.name, seed_dir
                    )
                    try:
                        with _seed_folder_held(local_settings.parent, seed_dir, pin_refused):
                            fd = os.open(target, flags, 0o600, **at)
                        break
                    except FileNotFoundError:
                        # A sibling's teardown removed the folder as empty after
                        # the folder step above: make it again, as this session's.
                        if attempt == _SEED_CREATE_ATTEMPTS:
                            raise
                        if seed_dir >= 0:
                            os.close(seed_dir)
                            seed_dir = -1
                        seed_dir, created = _open_seed_folder(local_settings.parent, pin_refused)
                        if created is not None:
                            self._claude_settings_dir_identity = created
            except FileExistsError:
                # A sibling won the create race. When its just-written seed is
                # already recorded and shareable with this payload, share it
                # exactly as the pre-existing-file branch above does. The poll
                # exists ONLY for the winner's persist still being in flight
                # (one local sidecar write, ordinarily milliseconds). It ends
                # early only once a durable record naming THIS payload's bytes
                # exists: that is the winner's record for a byte-identical
                # seed, so a share attempted AFTER seeing it either lands or
                # can never converge (the disk differs from the record). A
                # record with any OTHER digest ends nothing -- it may be a
                # stale entry a killed session left for a file since gone,
                # published before the winner's matching one -- so the poll
                # waits for the deadline, which bounds everything else. The
                # record is read BEFORE each share, never after a failed one:
                # a matching record landing between the two would otherwise
                # end the poll on a share that never saw it.
                want = (len(payload.encode("utf-8")), seed_provenance.digest(payload))
                deadline = time.monotonic() + 2.0
                while True:
                    settled = seed_provenance.recorded_durable(local_settings) == want
                    if self._share_sibling_settings_seed(local_settings, payload):
                        self._invalidate_session_mcp_projection()
                        return
                    if settled or time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
                self._invalidate_session_mcp_projection()
                # The same guarded exclusion as a file that was there before.
                if not self._exclude_foreign_local_settings(local_settings, payload):
                    self._log_declined_share(local_settings)
                return
            with os.fdopen(fd, "wb") as handle:
                made_seed = os.fstat(fd)
                handle.write(payload.encode("utf-8"))
        if (
            seed_dir >= 0
            and pinned_parent_replace_supported()
            and not _seed_folder_still_named(local_settings.parent, seed_dir)
        ):
            # Another folder took the name after the pin, so the write sits where the
            # session does not read: recording it would call whatever the name now
            # holds Crew's own. Take it back through the pin and claim nothing.
            mine = (len(payload.encode("utf-8")), seed_provenance.digest(payload))
            if reseed_aside is not None:
                # ``_retract_reseed`` through the pin: only this write's own bytes go,
                # and the earlier seed returns without replacing anything.
                taken = self._claim_pathname_if_ours(local_settings, mine, parent_fd=seed_dir)
                if taken is not None:
                    pinned_fs.unlink_verified(seed_dir, taken[0].name, taken[1])
                    pins = {"src_dir_fd": seed_dir, "dst_dir_fd": seed_dir}
                    with suppress(NotImplementedError):
                        platform_compat.rename_noreplace(
                            reseed_aside[0].name, local_settings.name, **pins
                        )
                reseed_aside = None
                self._claude_settings_authored = False
                self._claude_settings_written = None
                # Teardown hands an owner's holder back; the handler below, an adoption's.
                self._claude_settings_claim_unrevoked = not adopted
            elif self._settings_path_holds(local_settings, mine, dir_fd=seed_dir):
                # An in-place edit keeps the created inode; leave it unless our bytes remain.
                pinned_fs.unlink_verified(
                    seed_dir, local_settings.name, (made_seed.st_dev, made_seed.st_ino)
                )
            self._permission_surface_share_validated = False
            self._invalidate_session_mcp_projection()
            raise OSError(f"{local_settings.parent} was replaced during the seed write")
    except BaseException:
        if reseed_aside is not None:
            # The re-seed did not complete: whatever the pathname holds, take
            # back only a file whose bytes are this write's own, and put the
            # still-recorded prior bytes back without clobbering anything
            # else. The path stays the adoptable seed it was before.
            with suppress(OSError):
                self._retract_reseed(local_settings, payload, reseed_aside)
        if adopted:
            logger.info(
                "re-seed of the orphaned settings seed at %s did not land; releasing the "
                "claim so a later session can still adopt and repair it",
                local_settings,
            )
            if not seed_provenance.release(local_settings, self._seed_owner):
                logger.warning(
                    "could not durably release Crew's adopted claim on %s; retaining it "
                    "until a later retry or process exit",
                    local_settings,
                )
        raise
    finally:
        if seed_dir >= 0:
            os.close(seed_dir)
    # Durable half of the same claim, so the NEXT process can still recognize
    # this file as Crew's after a kill that skips the reset path.
    #
    # NOT best-effort, and taken BEFORE the instance flags rather than after.
    # An unrecorded seed is the one state nothing on the host can repair: this
    # session would still unlink it, but a kill before teardown leaves a
    # ``permissions.defaultMode`` the user never approved behind a file no later
    # session is permitted to re-seed or remove, because ownership is the record.
    # So if the grant cannot be made durable the seed is WITHDRAWN rather than
    # left behind -- the session then runs on the adapter's own defaults, which
    # is the same thing a cold advertised-model cache already does.
    if not seed_provenance.record(local_settings, payload, self._seed_owner):
        logger.warning(
            "could not durably record Crew's claim on %s; withdrawing the seed just "
            "written rather than leaving a permission mode no later session is allowed "
            "to clean up. This session runs without %s.",
            local_settings,
            _CLAUDE_NO_SEED_LOSSES,
        )
        if reseed_aside is not None:
            # A re-seed: the prior bytes are still the ones the durable record
            # names (the record for the NEW bytes publishes only once its
            # persist lands), so putting them back returns the path to exactly
            # the recognized, repairable state it was in before this write --
            # and, for a sharer riding the owner's re-seeds, the very bytes it
            # validated. No sharer can exist for the NEW bytes: a record that
            # never became durable is invisible to share().
            self._retract_reseed(local_settings, payload, reseed_aside)
            reseed_aside = None
            if adopted:
                # Back to the adoptable orphan it was; hand the slot back.
                if not seed_provenance.release(local_settings, self._seed_owner):
                    logger.warning(
                        "could not durably release Crew's adopted claim on %s; "
                        "retaining it until a later retry or process exit",
                        local_settings,
                    )
            # An owner (adopted=False) keeps its live slot and its prior
            # written payload: the restored file is still its own seed.
            return
        # O_EXCL create: settle atomically against a sibling's share validation.
        # A sharer that validated this exact payload keeps the pathname and
        # durable record; otherwise take back only the inode that still holds
        # this session's payload. A foreign replacement stays in place.
        with seed_provenance.SETTLE_LOCK:
            if seed_provenance.has_sharers(local_settings):
                logger.warning(
                    "could not durably record Crew's claim on %s; a live sibling "
                    "validated these bytes, so leaving the seed in place for it "
                    "rather than unlinking a permission file its tools were "
                    "delivered against",
                    local_settings,
                )
                if not seed_provenance.release(local_settings, self._seed_owner):
                    logger.warning(
                        "could not durably release Crew's failed seed claim on %s; "
                        "retaining it until a later retry or process exit",
                        local_settings,
                    )
                self._permission_surface_share_validated = False
                self._invalidate_session_mcp_projection()
                return
            encoded = payload.encode("utf-8")
            taken = self._claim_pathname_if_ours(
                local_settings, (len(encoded), hashlib.sha256(encoded).hexdigest())
            )
            if taken is not None:
                with suppress(OSError):
                    pinned_fs.unlink_verified_by_name(
                        local_settings.parent, taken[0].name, taken[1]
                    )
            if not seed_provenance.forget(local_settings, self._seed_owner):
                # The sidecar is unwritable, which is why we are here at all. It
                # still names the PREVIOUS digest, and the file it described is now
                # gone, so ``_persist``'s prune drops the entry on the next
                # successful write and nothing matches it in the meantime. Hand the
                # live slot back so a replacement client in this process is not
                # wedged behind a claim nobody is using.
                if not seed_provenance.release(local_settings, self._seed_owner):
                    logger.warning(
                        "could not durably release Crew's failed seed claim on %s; "
                        "retaining it until a later retry or process exit",
                        local_settings,
                    )
            # Nothing Crew governs is at the pathname now (the seed was taken back,
            # or a foreign file this session never validated stands there), so the
            # sharer half of the governance flag must not carry in from entry: a
            # validated sharer re-creating its vanished seed arrives here with it
            # still set. Same pair as the two vacant-pathname declines above -- the
            # flag, and the projection cached under it, because the cache serves
            # without re-reading the flag. The reader lease itself is retained, as
            # at those declines: it does not feed governance, and teardown
            # withdraws it only while the lease flag is set.
            self._permission_surface_share_validated = False
            self._invalidate_session_mcp_projection()
            return
    if reseed_aside is not None:
        # The grant for the new bytes is durable; the moved old seed is done.
        # Best-effort: a leftover ``.crew-gc`` is litter the next fresh seed
        # ignores, not a reason to fail a write that already landed.
        with suppress(OSError):
            pinned_fs.unlink_verified_by_name(
                local_settings.parent, reseed_aside[0].name, reseed_aside[1]
            )
        reseed_aside = None
    # Only a file Crew created AND still owns is ever overwritten or removed.
    # Set AFTER the write and after the durable record, so a failure in either
    # propagates with the claim exactly as it was: an adoption leaves no instance
    # flag for reset to act on, and a re-seed of Crew's own file leaves the
    # record describing the bytes that are still on disk.
    # A client that arrived as a SHARED READER becomes the AUTHOR here.
    # ``record`` atomically removed its reader lease in the same durable
    # transaction, so the mirrored flag moves only after that call succeeds.
    if getattr(self, "_claude_settings_shared", False):
        self._claude_settings_shared = False
    self._permission_surface_share_validated = False
    self._claude_settings_authored = True
    self._claude_settings_written = payload
    # The durable owner holder ``record`` just published IS this client's claim
    # again, so nothing is left un-revoked from an earlier foreign replace:
    # teardown's ordinary settle transaction hands it back from here.
    self._claude_settings_claim_unrevoked = False
    self._invalidate_session_mcp_projection()


async def _reseed_after_capture(self: ClaudeAcpClient) -> None:
    """Re-seed settings.local.json once the backend's model list is known.

    The spawn-time seed necessarily runs BEFORE ``session/new`` --
    ``permissions.defaultMode`` and ``permissions.deny`` have to be on disk by
    the time the adapter builds its ``SettingsManager``. That is exactly why it
    cannot write the model keys on a first-ever session: the advertised-model
    cache is still cold, and the only list available to it would be a guessed
    one. So the model half of the seed lands here instead, once
    ``_capture_available_models`` has warmed that cache — which is what makes
    the file name a model actually IN the allowlist shipped beside it.

    Before this step existed the seed was written once, before capture, and
    never revisited: session 1 wrote a registry-derived list and session 2 (see
    :mod:`kiro_crew.acp.seed_provenance`) was not even allowed to correct it.

    **Called from the pre-existing ``_uses_advertised_model_selection`` branch
    beside the model-cache persist, NOT from a step of its own.** Adding a step
    to :meth:`_initialize_session` would put a new conditional and a new await
    on the first-class Kiro construction path in service of an adapter, which
    harness-parity H13 forbids however the predicate is spelled -- the test is
    not whether the Kiro path still works, it is whether it changed at all.
    Riding a branch that already exists changes no line Kiro executes, and it
    is the honest home for the work besides: this method exists BECAUSE the
    backend advertises its own model list, which is the very capability that
    branch tests.

    The two capability sets are independent opt-ins, though, so the seeding
    half is tested here rather than assumed from the caller's gate.

    Off-loop (touches disk), and a failure costs model fidelity, not the
    session.
    """
    if not self._seeds_local_settings:
        return
    try:
        await asyncio.to_thread(self._write_claude_local_settings)
    except (OSError, ValueError, TypeError):
        logger.warning("post-capture re-seed of settings.local.json failed", exc_info=True)


async def _seed_session_settings(self: ClaudeAcpClient) -> None:
    """Seed this session's settings file before its launch, off the loop.

    A seed that cannot be written costs model/permission fidelity, not the
    session: the adapter falls back to its own settings sources, and tool calls
    still route through the host gate. The credential-path and write-protected ask
    rules the payload and the session envelope carry are built first, each on its own,
    whatever becomes of the file.
    """
    await _prepare_claude_credential_asks(self)
    await _prepare_claude_write_asks(self)
    try:
        await asyncio.to_thread(self._write_claude_local_settings)
    except (OSError, ValueError, TypeError):
        logger.warning("initial seed of settings.local.json failed", exc_info=True)


def _write_settings_seed(self: ClaudeAcpClient) -> None:
    """Re-seed this session's ``settings.local.json`` (:meth:`_write_claude_local_settings`)."""
    self._write_claude_local_settings()
