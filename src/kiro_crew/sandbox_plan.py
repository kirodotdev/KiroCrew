"""What one sandboxed spawn masks, seals and re-opens, decided once for both backends.

:func:`plan_confinement` turns a :class:`SandboxRequest` (the tier and the caller's
extra paths) and a :class:`PlanHost` (where those things live on this host) into a
:class:`ConfinementPlan`. Two renderers read the plan: the Linux namespace launcher
(``sandbox_launcher.render_namespace_launcher``) and the macOS Seatbelt profile
(``sandbox_seatbelt.render_seatbelt_profile``). Every mask rule lives here, so both
programs follow one decision. What a renderer cannot express is declared once in
:data:`CAPABILITIES` and read by the planning both backends share; the rest of each
backend's shape -- one flat mask list for the launcher, a rule set per masked tree for
Seatbelt -- is its own planner, which :func:`plan_confinement` picks by backend.

The planner is pure. It reads nothing but its arguments: no filesystem call, no
environment, no clock and no logging, so the same ``(request, host)`` pair always gives
the same plan. Everything that needs the host -- the tier lists the platform policy
supplies, the relocated data-home spellings, the voice-runtime paths, the identity a
pre-spawn pass observed, ``realpath`` of a carve-out candidate -- arrives in the
:class:`PlanHost`, which ``kiro_crew.sandbox`` gathers before it plans. A refusal the
plan makes (a private window that would lift a mask, a carve-out that would re-open a
seal) is returned in :attr:`ConfinementPlan.refusals` for the caller to log.

Stdlib only: the namespace launcher program cannot import ``kiro_crew``, and nothing
here needs it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: The two renderers a plan is made for.
BACKEND_NAMESPACE = "namespace"
BACKEND_SEATBELT = "seatbelt"

#: The leaf name of the governance cache directory: a cache an ``extra_visible_dirs``
#: entry lifts stays read-only, because its metadata records the source the next boot
#: trusts.
POLICY_CACHE_LEAF = "policy_cache"

#: The gateway-only voice-runtime subtree, below the data home's ``run``.
VOICE_RUNTIME_LEAF = os.path.join("run", "voice-runtime")


@dataclass(frozen=True)
class RendererCapabilities:
    """What a renderer can express, read by the planner instead of a backend name.

    Each field is one place where the Linux namespace launcher and the macOS Seatbelt
    profile reach a different answer for the same request, on purpose, and each changes
    the plan of either backend when it changes. Naming it here keeps the difference a
    decision someone can read, rather than two builders that happen to disagree.
    """

    #: Tier directories the cc tier leaves VISIBLE, because the renderer cannot mask a
    #: directory while re-exposing one file inside it. Neither renderer needs it today:
    #: the Linux launcher restores a read-only copy of ``~/.aws/config`` into the empty
    #: mask, and Seatbelt denies the ``~/.aws`` subpath with a ``require-not literal``
    #: exception for ``~/.aws/config`` (the same shape as ``~/.ssh/known_hosts``). So
    #: on both backends cc hides the credentials file and the SSO caches and keeps
    #: only ``config`` readable.
    cc_unmaskable_dirs: frozenset[str]


#: The declared capabilities of each renderer.
CAPABILITIES: Mapping[str, RendererCapabilities] = {
    BACKEND_NAMESPACE: RendererCapabilities(
        cc_unmaskable_dirs=frozenset(),
    ),
    BACKEND_SEATBELT: RendererCapabilities(
        cc_unmaskable_dirs=frozenset(),
    ),
}


@dataclass(frozen=True)
class SandboxRequest:
    """What one spawn asks of the sandbox: its tier, its backend and its extra paths.

    Built by ``kiro_crew.sandbox`` from the keyword arguments its spawn entry points
    already take. The identity fields (``*_ids``, ``fail_closed_file_masks``,
    ``required_mask_targets``, ``mask_occupants``, ``crew_home_aliases``) are what the
    pre-spawn passes observed, carried so the launcher can refuse a substituted object;
    only the namespace backend reads them.
    """

    tier: str
    backend: str = BACKEND_NAMESPACE
    strip_python_env: bool = False
    forward_ssh_auth_sock: bool = False
    extra_hidden_dirs: tuple[str, ...] = ()
    #: Seal EVERY ``extra_hidden_dirs`` mask of this request read-only when it is
    #: windowless: a data-loss mask where a silently-discarded write is the bug (a cron
    #: whose spawn hides directories it must not read from). The caller opts in for the
    #: whole request; a spawn that also exposes a file read-only or needs a writable
    #: mask simply does not set this. False by default, so a spawn seals nothing unless
    #: it asks.
    seal_hidden_dirs: bool = False
    extra_hidden_dir_ids: tuple[tuple[str, int, int], ...] = ()
    extra_alias_credential_ids: tuple[tuple[int, int], ...] = ()
    extra_visible_dirs: tuple[str, ...] = ()
    extra_private_dirs: tuple[str, ...] = ()
    extra_private_dir_ids: tuple[tuple[str, int, int], ...] = ()
    #: Directories inside one of THIS request's ``extra_hidden_dirs`` re-opened
    #: read-only and live: the real tree, never a copy, so a file written after the
    #: spawn is read too. A window like ``extra_private_dirs`` except that nothing
    #: inside it can be written, renamed or hard-linked. One under no caller mask opens
    #: nothing.
    extra_readonly_windows: tuple[str, ...] = ()
    extra_writable_dirs: tuple[str, ...] = ()
    extra_expose_files: tuple[str, ...] = ()
    fail_closed_file_masks: tuple[tuple[str, int, int], ...] = ()
    required_mask_targets: tuple[str, ...] = ()
    #: Name -> the identity a pre-spawn pass recorded for it: ``(dev, ino, is_link)``,
    #: optionally followed by the kind the name reached and the referent's dev and ino.
    mask_occupants: tuple[tuple[str, tuple[int, ...]], ...] = ()
    crew_home_aliases: tuple[tuple[str, str, int, int], ...] = ()
    #: ``(record path, nonce, names)``: where the gateway records the config files it
    #: published (``config.write_provenance``), so the launcher can tell the gateway's own
    #: save of one of *names* from a substituted object. Empty: no name is vouched for.
    published_file_record: tuple[str, str, tuple[str, ...]] | tuple[()] = ()
    #: A directory the launcher enters after every seal and before it execs, so the
    #: agent starts in it through the sealed mount; it must then be read-only and
    #: empty, or the launch fails closed. Empty: the agent starts in the launcher's
    #: own working directory (an app agent's launch copy sets it,
    #: ``apps.agent_launch.launch_process_cwd``).
    exec_cwd: str = ""
    #: The folder the spawn works in. Its project MCP files
    #: (``project_mcp_files.project_mcp_targets``) join the kiro-cli seals, so a
    #: server planted there cannot start in the next session, and a tool store its own
    #: variable moves inside it is not masked unless the folder holds ``$HOME`` or a link
    #: the agent could replace leads to it or to the store (``sandbox_moved_stores``).
    #: Empty: none sealed.
    project_folder: str = ""


@dataclass(frozen=True)
class CarveoutProbe:
    """What the host said about one ``extra_writable_dirs`` candidate.

    ``lexical`` is the normalized absolute spelling, ``canonical`` its ``realpath``,
    and ``is_dir`` whether the canonical spelling is an existing directory.
    """

    raw: str
    lexical: str
    canonical: str
    is_dir: bool


@dataclass(frozen=True)
class PlanHost:
    """Where the things a plan names live on this host, gathered before planning.

    Two adapters fill it: ``kiro_crew.sandbox`` reads the live host (the platform
    policy, the data home, the voice-runtime cache, the pod environment), and a test
    builds one from literals. Every field is data, so a plan never reaches past it.
    """

    #: The gateway's ``$HOME``; every tier entry is relative to it.
    home: str
    #: The working directory a relative caller path is resolved against.
    cwd: str = "/"
    #: The tier's directory list, ``$HOME``-relative, as the platform policy supplies it.
    tier_dirs: tuple[str, ...] = ()
    #: Resolved spellings of existing tier mask sources that differ from their names.
    #: Read-only windows must not shadow a mask reached through a symlink.
    mask_target_spellings: tuple[str, ...] = ()
    #: The stores a tier entry hides at its ``$HOME`` default, where the tool's own
    #: variable in the gateway's environment moved them: folders, masked like a tier
    #: entry, and single files, masked like :attr:`cc_files`; and the same entries in a WSL
    #: host's Windows profiles (``sandbox_wsl_profiles``). They may sit in the person's
    #: own folders, so like :attr:`project_mcp_targets` they never refuse an operator's
    #: write exception that holds them: the mask is applied after it and lands on top.
    moved_store_dirs: tuple[str, ...] = ()
    moved_store_files: tuple[str, ...] = ()
    #: Files kept readable, as a copy, inside the :attr:`moved_store_dirs` that hide them.
    store_copies: tuple[str, ...] = ()
    #: Seatbelt only: of each policy file a governance variable names, its name, each link
    #: on its walk and the file, each carved out of a moved store folder's read deny where
    #: it lies in it. The namespace backend masks no store that holds any step of that walk.
    moved_store_exposed: tuple[str, ...] = ()
    #: ``$HOME``-relative single files the cc and strict tiers mask.
    cc_files: tuple[str, ...] = ()
    #: ``$HOME``-relative files the cc tier re-exposes read-only inside a masked tree.
    cc_expose_files: tuple[str, ...] = ()
    #: Seatbelt only: ``$HOME``-relative tier entries whose masks take no unlink deny,
    #: because a tool there replaces a file by renaming a temp file over it.
    unlink_exempt_dirs: tuple[str, ...] = ()
    #: ``$HOME``-relative crew-home ceilings, sealed read-only.
    crew_readonly_targets: tuple[str, ...] = ()
    #: ``$HOME``-relative crew-home leaves the sandbox hides, and the desktop app's cookie
    #: jars; Seatbelt write-seals each.
    crew_hidden_dirs: tuple[str, ...] = ()
    #: Masked trees whose namespace stand-in is sealed read-only, private windows
    #: included (:attr:`Mask.seal_around_windows`), as absolute paths in every spelling
    #: the mask list can carry: both ``$HOME`` spellings of the data home and a relocated
    #: one.
    sealed_mask_dirs: tuple[str, ...] = ()
    #: Crew-home leaves masked with an unreadable stand-in rather than an empty one.
    unreadable_mask_leaves: tuple[str, ...] = ()
    #: Environment prefixes scrubbed in every tier.
    sensitive_env_prefixes: tuple[str, ...] = ()
    #: Environment names scrubbed from agent spawns in the cc and strict tiers.
    agent_denied_env_keys: tuple[str, ...] = ()
    #: Interpreter environment scrubbed from a foreign Python subprocess.
    python_env_prefixes: tuple[str, ...] = ()
    #: A pod child's remapped home (``KIROCREW_OS_HOME``), or ``None`` outside a pod.
    pod_os_home: str | None = None
    #: Tier leaves NOT re-anchored under the pod home: the pod's own grant store.
    pod_grant_store_leaves: frozenset[str] = frozenset()
    #: Leaves re-anchored under the pod home in addition to the tier, while the grant
    #: store is carved out.
    pod_masked_subleaves: tuple[str, ...] = ()
    #: The governance cache's resolved path, when the data home is not under ``$HOME``.
    relocated_policy_cache_dirs: tuple[str, ...] = ()
    #: The resolved crew-home hidden leaves that differ from their ``$HOME`` spelling.
    relocated_crew_hidden: tuple[str, ...] = ()
    #: The resolved crew-home ceilings that differ from their ``$HOME`` spelling.
    relocated_crew_readonly: tuple[str, ...] = ()
    #: md-notebook state directories that must be masked whole: a planted link in their
    #: chain stopped the sweep from deleting an orphan through it.
    md_notebook_degraded_dirs: tuple[str, ...] = ()
    #: The voice-runtime roots (lexical and canonical), hidden in every tier.
    voice_runtime_roots: tuple[str, ...] = ()
    #: Their ``run`` parents, readable but never writable.
    voice_runtime_parents: tuple[str, ...] = ()
    #: Every rename-sensitive ancestor of those parents.
    voice_runtime_ancestor_guards: tuple[str, ...] = ()
    #: kiro-cli's own trusted files, sealed read-only: the agents tree, its user MCP
    #: registry (``settings/mcp.json``), the user's hooks directory and every installed
    #: app's ``app.json``.
    kiro_agents_targets: tuple[str, ...] = ()
    #: The project MCP files of :attr:`SandboxRequest.project_folder`, the files and
    #: folders a hook link reaches outside the hooks folder, the configured
    #: ``agent.kiro_hooks_dir`` folder and the policy files the governance variables
    #: name, sealed read-only. Names in the person's own folders, so unlike the other
    #: seals they never refuse a writable exception, window or carve-out that holds
    #: the folder: the seal is applied after those and lands on top of them.
    project_mcp_targets: tuple[str, ...] = ()
    #: Namespace-only candidates for sealing a broken hook link's first absent name.
    #: Each pair is ``(absent_name, holding_folder)``. The namespace plan decides the
    #: folder after every mount is known. Empty on Seatbelt.
    broken_hook_folders: tuple[tuple[str, str], ...] = ()
    #: Namespace-only host mount points read when :attr:`broken_hook_folders` is nonempty.
    #: ``None`` means the host mount table could not be read.
    host_mount_points: tuple[str, ...] | None = ()
    #: The existing folders above :attr:`project_mcp_targets` and above the gateway
    #: checkouts' git control files (:attr:`git_control_readonly`), guarded against rename
    #: like :attr:`readonly_ancestor_guards` (namespace: those this uid could rename).
    #: Emitted only, never checked against an exception, window or carve-out, for the
    #: same reason as the targets: the person's project folder must stay writable.
    project_ancestor_guards: tuple[str, ...] = ()
    #: Seatbelt only: the project folder itself (as given and resolved) when it is one of
    #: those guards, taken out of :attr:`project_ancestor_guards`. Emitted the same way.
    project_root_guards: tuple[str, ...] = ()
    #: The resolved Bot records that gate an approval (the Bot-move ledger and the
    #: revoked-approvals record), sealed read-only.
    mate_ledger_targets: tuple[str, ...] = ()
    #: The running gateway's packaged install tree (both spellings), sealed read-only.
    #: Empty for an editable or from-source checkout.
    install_root_targets: tuple[str, ...] = ()
    #: Every entry resolving a read-only seal (``run``, the kiro agents tree, the Bot-move
    #: ledger, the crew-home ceilings, the install tree) steps on, links included, and the
    #: parents of its own spelling: renaming one carries the seal away. Seatbelt gets every
    #: one; the namespace backend only those this uid could rename, since it pins each with
    #: a mount.
    readonly_ancestor_guards: tuple[str, ...] = ()
    #: The EXISTING ancestors of each ``extra_hidden_dirs`` entry (namespace: those this uid
    #: could rename). A missing folder holds nothing a rename could carry away, and a deny
    #: on its name would stop the child creating it, so the host lists only what exists now.
    caller_ancestor_guards: tuple[str, ...] = ()
    #: Namespace only: the ``apps/<app>`` folder of each app that declares a credential
    #: mask, taken out of :attr:`readonly_ancestor_guards` and pinned AFTER the masks,
    #: so the masks and ``data/``'s pin stay on the mount the rename keeps when a keep-data
    #: uninstall or an install over kept data replaces that folder.
    mask_parent_pins: tuple[str, ...] = ()
    #: The gateway's own checkouts' git control files (``config``, ``hooks/``,
    #: ``info/`` ...), sealed read-only (``sandbox_git_control``). Like
    #: :attr:`project_mcp_targets` they sit in the person's own folder, so they never
    #: refuse an operator's write exception that holds the checkout: the seal is applied
    #: after the exception and lands on top of it. Their parents are guarded through
    #: :attr:`project_ancestor_guards`.
    git_control_readonly: tuple[str, ...] = ()
    #: The probes for each absolute ``extra_writable_dirs`` candidate.
    carveout_probes: tuple[CarveoutProbe, ...] = ()
    #: The canonical spellings of the sealed ``app-sources`` roots that differ from the
    #: ones the plan seals (a data home reached through a symlink), so an installer
    #: carve-out's canonical spelling still lies inside a carveable parent.
    installer_canonical_parents: tuple[str, ...] = ()
    #: The operator's ``agent.sandbox_readonly_paths``, one probe per configured entry
    #: (``~`` already expanded). Empty when the key is unset, which plans exactly what
    #: it planned before the key existed.
    operator_readonly_probes: tuple[CarveoutProbe, ...] = ()
    #: The operator's ``agent.sandbox_readonly_exceptions``, probed the same way.
    operator_exception_probes: tuple[CarveoutProbe, ...] = ()
    #: The installed apps' ``data/`` folders (canonical); see :attr:`ConfinementPlan.app_data_open`.
    app_data_dirs: tuple[str, ...] = ()
    #: Namespace only: for each operator read-only entry, by its canonical spelling, the
    #: parents this uid could rename. The plan pins those of the entries it ACCEPTS, so
    #: an entry it refuses pins nothing.
    operator_parent_pins: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: The real uid and gid the namespace launcher maps.
    uid: int = 0
    gid: int = 0
    #: Whether the host's ssh accepts ``StrictHostKeyChecking=accept-new``.
    ssh_accept_new: bool = False
    #: Namespace only: the data home's ``config.json`` as an operator would type it, for
    #: the launcher's own refusals to name. Empty for the default home: the launcher
    #: already names ``~/.kiro/crew/config.json``.
    config_file_display: str = ""
    #: Seatbelt only: regexes (POSIX ERE, matched against the whole path) naming host
    #: UNIX sockets the agent must not ``connect()`` to. Each is a socket an unconfined
    #: host process listens on and trusts its caller's uid alone, so a same-uid agent
    #: reaching it would borrow that process's authority. The gateway's own API socket is
    #: never one of them: the in-sandbox MCP servers reach the gateway through it.
    denied_socket_patterns: tuple[str, ...] = ()
    #: Seatbelt only: the subset of :attr:`denied_socket_patterns` whose directory no
    #: other rule write-seals (the system temp dir is agent-writable). The profile also
    #: denies writing and hard-linking these paths, so the agent cannot rename or link
    #: the socket file to a name the connect deny does not match.
    sealed_socket_patterns: tuple[str, ...] = ()
    #: Whether a per-user systemd manager keeps ``/run/user/$UID`` coherent across
    #: session churn. False steers the launcher's bind-source stand-in root to the
    #: durable host-wide ``/dev/shm`` ahead of the volatile ``/run/user/$UID``; see
    #: :func:`namespace_payload`. Default False so a host built from literals, and
    #: every non-namespace backend, takes the durable order.
    runtime_dir_durable: bool = False
    #: Namespace only: the per-user service manager's and the session buses' endpoints a
    #: sandboxed process must not reach. A same-uid caller on either can ask a host
    #: process to start a program, and that program runs outside the sandbox.
    #: :attr:`session_service_dirs` are masked as directories (the manager's
    #: ``systemd`` directory, the accessibility bus directory), so a socket the manager
    #: re-creates inside one stays hidden; :attr:`session_bus_sockets` are single socket
    #: names masked as files (the session bus socket and any socket a bus address
    #: names). Both list only what exists when the plan is built.
    session_service_dirs: tuple[str, ...] = ()
    session_bus_sockets: tuple[str, ...] = ()
    #: Namespace only: this spawn leaves the user manager and the buses reachable and
    #: keeps the caller's bus address (a pod unit call whose call site asked for it).
    #: Both lists above are empty then.
    session_services_kept: bool = False
    #: Namespace only: the directory the launcher hands tmux as ``TMUX_TMPDIR``
    #: (``sandbox_tmux._tmux_socket_dir``), or "" when no private directory could be made.
    tmux_tmpdir: str = ""


@dataclass(frozen=True)
class Mask:
    """One masked tree and everything the plan decided about it.

    ``origin`` is ``"tier"`` for an entry the tier or the host derived and
    ``"caller"`` for an ``extra_hidden_dirs`` entry. ``windows`` are the private windows
    re-opened inside it, ``window_ancestors`` the directories ``realpath`` must stat to
    reach them, ``exposed`` the files carved out of its read deny, and
    ``exposed_ancestors`` the directories ``realpath`` must stat to reach those.
    """

    path: str
    origin: str
    windows: tuple[str, ...] = ()
    window_ancestors: tuple[str, ...] = ()
    exposed: tuple[str, ...] = ()
    exposed_ancestors: tuple[str, ...] = ()
    #: The CALLER explicitly opted this mask in to a read-only seal when it carries no
    #: writable window (``SandboxRequest.seal_hidden_dirs`` seals every caller mask of the
    #: request): a data-loss mask where a silently-discarded write is the bug (a cron
    #: whose spawn hides directories it must not read from). Default ``False`` so NO mask
    #: is sealed unless its creator asks -- a tier credential dir, a window-exposed mask,
    #: and every caller mask of a request that did not opt in keep their writable
    #: stand-in, which is what the launcher's own ``restore_exposed_files`` and the vendor
    #: CLIs depend on. The seal is NOT inferred from exposure or path.
    seal_readonly: bool = False
    #: The stand-in is sealed read-only whether or not private windows are bound inside it
    #: (:attr:`PlanHost.sealed_mask_dirs`, the scratch root). Its windows are the only
    #: write surface the tree has, and each is a mount of its own that the seal leaves
    #: read-write; a write anywhere else under the tree then fails with EROFS instead of
    #: landing in the stand-in, as Seatbelt's write deny already refuses it on macOS.
    #: Namespace only.
    seal_around_windows: bool = False
    #: An ``extra_visible_dirs`` entry at or below this path lifted the mask.
    cancelled: bool = False
    #: A lifted governance cache stays read-only: its write and hardlink denies hold.
    read_only_when_cancelled: bool = False
    #: Seatbelt only: the tree also takes a write deny (the governance cache, the voice
    #: runtime, a crew-home secret). A bind mask blocks both directions in one rule.
    write_sealed: bool = False
    #: Seatbelt only: the tree may be a plain file, so it also takes a literal write deny.
    literal_write_sealed: bool = False
    #: Seatbelt only: a tier credential tree, or a folder store a tool's setting moves out
    #: of one, that is not write-sealed. Its root and its entries cannot be moved or
    #: deleted, because the read deny is a path rule that a moved entry would leave
    #: behind; writing in place and creating files stay allowed.
    unlink_sealed: bool = False


@dataclass(frozen=True)
class Cancellation:
    """A mask an ``extra_visible_dirs`` entry lifted, and what still holds on it."""

    path: str
    #: The visible entries at or below the mask that lifted it.
    by: tuple[str, ...]
    #: Whether the lifted tree is still sealed read-only (the governance cache).
    read_only: bool


@dataclass(frozen=True)
class Refusal:
    """A window or carve-out the plan refused, as the log record the caller emits."""

    kind: str
    message: str
    args: tuple[Any, ...] = ()


@dataclass(frozen=True)
class NamespaceIdentities:
    """What the pre-spawn passes observed, as the namespace launcher carries it.

    Serialized and never re-derived: the plan is made on the gateway's event loop, where
    ``test_the_builder_does_not_stat_the_hidden_paths`` and
    ``test_the_planner_reads_nothing_but_its_arguments`` forbid any filesystem probe,
    because one stat per path per async spawn blocks every session on a stalled network
    home. Each field is empty for a caller that passes nothing, so that caller's launcher
    behaves exactly as before.
    """

    #: Identities for MASK ROOTS, taken by the producer in the act that chose the name. A
    #: mask root is carried by name, and the child masks whatever answers to that name: a
    #: real directory renamed onto it is masked in the original's place while the original
    #: stays readable at its new name, which the name alone cannot detect. An entry binds
    #: the mask to one directory identity, and the child refuses the spawn when it cannot
    #: mask that identity -- a skipped mask leaves the tree exposed. A root with no entry
    #: keeps the plain name behaviour.
    hidden_dir_ids: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    #: Identities the PRODUCER took when it approved each window. A window with no entry
    #: is one whose producer supplied none, and the child treats it exactly as before; only
    #: a producer that vouches for an inode gets the stricter check.
    private_dir_ids: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    #: INODES, not roots: the per-app credentials that already carry a second hard link,
    #: as the parent read them. The child's own scan builds its set from the masked
    #: directories at DEPTH 1 -- a measured choice, because deepening it walks every masked
    #: tree on every spawn -- so ``apps/<app>/.app_secret``, one level below a mask root,
    #: never enters it. The child cannot read those paths itself: it masks that tree in the
    #: same process, so a stat there reports ENOENT and the walk arms on nothing. Pairs
    #: computed before any mask existed are the only form that survives the crossing.
    alias_credential_ids: tuple[tuple[int, int], ...] = ()
    #: The masked files whose ABSENCE at mask time is a fault rather than "nothing to
    #: hide". Every other entry is skipped when absent on purpose, but these were
    #: DISCOVERED to exist moments ago, as the second name of a credential leaf, so a path
    #: that is gone now was renamed between the discovery and the mount and the bytes are
    #: readable under whatever it is called instead. The link count is required too: a
    #: single-linked file at the same path is something else that appeared there.
    fail_closed_file_masks: tuple[tuple[str, int, int], ...] = ()
    #: Established targets whose absence at mask time is a fault, minus every target
    #: nested under a directory the launcher masks first.
    required_mask_targets: tuple[str, ...] = ()
    mask_occupants: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    crew_home_aliases: tuple[tuple[str, str, int, int], ...] = ()
    published_file_record: tuple[str, str, tuple[str, ...]] | tuple[()] = ()


@dataclass(frozen=True)
class ConfinementPlan:
    """The decided confinement of one spawn, for one renderer.

    ``masks`` hold every masked tree in rule order. The namespace launcher bind-masks
    each uncancelled one (:attr:`sensitive_dirs`); Seatbelt renders each as deny rules.
    ``readonly`` are sealed read-only, ``writable`` the approved write carve-outs inside
    the sealed runtime parents, ``files`` the single masked files and ``expose`` the
    ``(source, name)`` files re-exposed read-only inside a masked tree.
    """

    backend: str
    tier: str
    home: str
    masks: tuple[Mask, ...]
    readonly: tuple[str, ...]
    runtime_parents: tuple[str, ...]
    #: Entries a rename of which would carry a seal away: Seatbelt write-denies each
    #: one, the namespace launcher binds each over itself (``parent_pins``).
    runtime_ancestor_guards: tuple[str, ...]
    files: tuple[str, ...]
    expose: tuple[tuple[str, str], ...]
    windows: tuple[str, ...]
    writable: tuple[str, ...]
    hide_ssh: bool
    ssh_dir: str
    ssh_known_hosts: str
    env_scrub_prefixes: tuple[str, ...]
    unreadable_mask_leaves: tuple[str, ...]
    ssh_accept_new: bool
    runtime_dir_durable: bool
    uid: int
    gid: int
    identities: NamespaceIdentities
    cancellations: tuple[Cancellation, ...]
    refusals: tuple[Refusal, ...]
    #: :attr:`SandboxRequest.exec_cwd`, carried to the namespace launcher.
    exec_cwd: str = ""
    #: :attr:`PlanHost.config_file_display`. Always empty on the Seatbelt plan.
    config_file_display: str = ""
    #: :attr:`PlanHost.denied_socket_patterns` plus, on ``strict`` with no ssh forward,
    #: :data:`LAUNCHD_SSH_AGENT`: Seatbelt ``network-outbound`` denies. Empty on the namespace plan.
    denied_socket_patterns: tuple[str, ...] = ()
    #: :attr:`PlanHost.sealed_socket_patterns` plus the same entry: Seatbelt ``file-write*``
    #: and ``file-link`` denies. Always empty on the namespace plan.
    sealed_socket_patterns: tuple[str, ...] = ()
    #: The operator's read-only directories (:func:`operator_readonly_layer`). Both
    #: renderers apply this layer BEFORE every crew rule, so a crew mask, seal or
    #: carve-out placed later always wins over it.
    operator_readonly: tuple[str, ...] = ()
    #: The operator's write exceptions, each inside one of :attr:`operator_readonly`.
    operator_writable: tuple[str, ...] = ()
    #: The :attr:`operator_writable` app ``data/`` folders, whose sub-mounts stay as they were.
    app_data_open: tuple[str, ...] = ()
    #: Seatbelt only: each operator read-only directory and its ancestors, denied as
    #: literal writes so a rename of a parent cannot move the tree out from under its
    #: path-based rule. On Linux a bind mount moves with its directory, and the parents
    #: the agent could rename are pinned through ``runtime_ancestor_guards`` instead.
    operator_ancestor_guards: tuple[str, ...] = ()
    #: Seatbelt only: :attr:`PlanHost.project_root_guards`, denied only the unlink half of
    #: a write, so a rename is refused while ``access(W_OK)`` on the project still passes.
    project_root_guards: tuple[str, ...] = ()
    #: :attr:`PlanHost.mask_parent_pins`, which the namespace launcher binds over
    #: themselves after every mask. Always empty on the Seatbelt plan.
    mask_parent_pins: tuple[str, ...] = ()
    #: The :attr:`windows` that are read-only (:attr:`SandboxRequest.extra_readonly_windows`):
    #: the namespace launcher remounts each one ``MS_RDONLY`` after binding it, and
    #: Seatbelt carves each one out of its mask's read deny only.
    readonly_windows: tuple[str, ...] = ()
    #: :attr:`PlanHost.session_bus_sockets`: socket names the namespace launcher masks
    #: as files. Always empty on the Seatbelt plan.
    bus_sockets: tuple[str, ...] = ()
    #: :attr:`PlanHost.session_services_kept`.
    session_services_kept: bool = False
    #: :attr:`PlanHost.tmux_tmpdir`. Always empty on the Seatbelt plan.
    tmux_tmpdir: str = ""
    #: Namespace-only outcomes for broken hook holding folders. Each entry is
    #: ``(absent_name, holding_folder, open_reason)``; an empty reason means the folder
    #: was sealed.
    broken_hook_folders: tuple[tuple[str, str, str], ...] = ()

    @property
    def sensitive_dirs(self) -> tuple[str, ...]:
        """The masked trees that stay masked, each spelling once."""
        return tuple(dict.fromkeys(m.path for m in self.masks if not m.cancelled))

    @property
    def seal_windowless_masks(self) -> tuple[str, ...]:
        """Masked trees to seal read-only when they carry no writable window.

        A mask is here ONLY because its creator opted in
        (``SandboxRequest.seal_hidden_dirs`` seals every caller mask of the request ->
        ``Mask.seal_readonly``): a data-loss mask where a silently-discarded write is the
        bug, e.g. a cron whose spawn hides directories it must not read from. There is NO
        inference -- not origin alone, not exposure, not path -- so a tier credential dir,
        a window-exposed mask (``~/.aws`` with ``~/.aws/config`` restored into it), and
        every caller mask of a request that did not ask keep their writable stand-in.
        Cancelled masks (a window lifts them) are excluded.
        """
        return tuple(
            dict.fromkeys(m.path for m in self.masks if not m.cancelled and m.seal_readonly)
        )

    @property
    def seal_windowed_masks(self) -> tuple[str, ...]:
        """Masked trees to seal read-only even when they carry a writable window.

        The masks marked :attr:`Mask.seal_around_windows`. The launcher binds every window
        before it seals, and the read-only remount changes the stand-in's own mount only,
        so the windows stay read-write. Cancelled masks are excluded.
        """
        return tuple(
            dict.fromkeys(m.path for m in self.masks if not m.cancelled and m.seal_around_windows)
        )

    @property
    def sensitive_files(self) -> tuple[str, ...]:
        """Every path the launcher's file loop is offered.

        The single masked files plus every masked tree: a caller's hidden path may be a
        FILE, and the launcher's two loops hide each kind differently, so every path
        goes in both lists and the child classifies it with its own ``isdir`` /
        ``isfile``. Classifying here would put a stat per entry in front of every spawn.
        """
        return tuple(dict.fromkeys([*self.files, *self.sensitive_dirs]))


# --------------------------------------------------------------------------- #
# Path rules, shared with ``kiro_crew.sandbox`` for the callers outside the plan.
# --------------------------------------------------------------------------- #


def absolute(path: str, cwd: str | None = None) -> str:
    """*path* as an absolute, normalized spelling, resolving a relative one against *cwd*.

    ``os.path.abspath`` reads the process working directory for a relative path, so the
    plan resolves against the host's recorded ``cwd`` instead; with ``cwd`` omitted this
    is exactly ``os.path.abspath``.
    """
    if cwd is None or os.path.isabs(path):
        return os.path.abspath(path)
    return os.path.normpath(os.path.join(cwd, path))


def hidden_path_contains_visible_path(
    hidden_path: str, visible_paths: tuple[str, ...], cwd: str | None = None
) -> bool:
    """Return whether hiding *hidden_path* would also hide a required path.

    A visible path EQUAL to or BELOW the hidden path cancels it; a visible ancestor does
    not. Lexical.
    """
    hidden = absolute(hidden_path, cwd)
    for item in visible_paths:
        visible = absolute(item, cwd)
        try:
            if os.path.commonpath((hidden, visible)) == hidden:
                return True
        except ValueError:
            continue
    return False


#: Host UNIX sockets a Seatbelt-confined agent must not connect to, as whole-path POSIX
#: EREs. Each listener runs outside the sandbox and trusts its caller's uid alone:
#:
#: - the local credential agent's sockets in the system temp dir (``/tmp`` is a link to
#:   ``/private/tmp`` on macOS, so both spellings match). One of them,
#:   ``mcs-agent.sock``, is the ssh agent that ``~/.ssh/config`` names as
#:   ``IdentityAgent``: it stays reachable whenever the spawn forwards the ssh agent
#:   (:attr:`SandboxRequest.forward_ssh_auth_sock`), since the ``standard`` tier keeps
#:   ``~/.ssh`` precisely so git-over-SSH works. Every other ``mcs-*.sock`` vends
#:   credentials or desktop state, not ssh, and is always denied;
#: - the tunnel sidecar's sockets in the data home's ``run`` dir, one pattern per
#:   spelling of that dir (:func:`denied_socket_patterns`).
#:
#: The gateway's own API socket (``dashboard_socket_path``) is deliberately NOT here: the
#: in-sandbox MCP servers reach the gateway through it, and a Seatbelt deny surfaces as
#: EPERM, which ``loopback_urlopen`` does not fall back from, so denying it would break
#: every Kiro Crew tool call an agent makes.
MCS_SOCKETS = r"^/(private/)?tmp/mcs-[^/]*\.sock$"
#: :data:`MCS_SOCKETS` minus ``mcs-agent.sock`` alone. ERE has no lookahead, so the name
#: part spells "any name but ``agent``" one prefix at a time; an unknown future
#: ``mcs-*.sock`` is denied rather than admitted.
MCS_SOCKETS_BUT_SSH_AGENT = (
    r"^/(private/)?tmp/mcs-([^a/][^/]*|a([^g/][^/]*)?|ag([^e/][^/]*)?"
    r"|age([^n/][^/]*)?|agen([^t/][^/]*)?|agent[^/]+)?\.sock$"
)
#: The launchd ssh agent's socket and its folder: denied and sealed on ``strict`` with no forward.
LAUNCHD_SSH_AGENT = r"^/(private/)?(tmp|var/run)/com\.apple\.launchd\.[^/]*(/Listeners)?$"
_TUNNEL_SIDECAR_SOCKET_LEAF = r"/tunnel-sidecar-[^/]*\.sock$"
_ERE_SPECIALS = frozenset(".[]()*+?{}|^$\\")


def ere_literal(path: str) -> str:
    """*path* as a POSIX ERE that matches it literally, safe inside a Seatbelt ``#"..."``.

    A double quote or newline cannot appear in that raw string, so each becomes ``.``:
    the deny then matches a little more than the path, never less.
    """
    return "".join("." if c in '"\n' else "\\" + c if c in _ERE_SPECIALS else c for c in path)


def credential_agent_socket_patterns(keep_ssh_agent: bool) -> tuple[str, ...]:
    """The credential agent's socket denies: all of them, or all but the ssh agent.

    These sockets live in the agent-writable temp dir, so the plan also write-seals them
    (:attr:`PlanHost.sealed_socket_patterns`). The sidecar's need no such seal: its
    ``run`` dir is already a write-sealed runtime parent.
    """
    return (MCS_SOCKETS_BUT_SSH_AGENT if keep_ssh_agent else MCS_SOCKETS,)


def denied_socket_patterns(
    run_parents: tuple[str, ...], *, keep_ssh_agent: bool
) -> tuple[str, ...]:
    """The Seatbelt socket denies for a host whose ``run`` dir has *run_parents* spellings.

    The credential agent's patterns, then the sidecar socket under every spelling
    (lexical and canonical, as the file rules use), since a path rule matches only the
    spelling it names.
    """
    sidecar = (f"^{ere_literal(run)}{_TUNNEL_SIDECAR_SOCKET_LEAF}" for run in run_parents)
    return tuple(dict.fromkeys((*credential_agent_socket_patterns(keep_ssh_agent), *sidecar)))


def is_policy_cache_dir(path: str) -> bool:
    """Whether *path* is a governance-cache directory, by leaf name.

    Matched on the leaf rather than against a resolved path so it holds for every
    spelling the dir lists carry -- the ``$HOME``-relative default, the legacy
    ``~/.kirocrew`` entry that the deny lists must keep covering, and the relocated
    form -- without a filesystem call on the spawn path.
    """
    return os.path.basename(path.rstrip("/" + os.sep)) == POLICY_CACHE_LEAF


def is_voice_runtime_dir(path: str) -> bool:
    """Whether *path* is the gateway-only voice runtime subtree."""
    normalized = os.path.normpath(path)
    return normalized.endswith(os.sep + VOICE_RUNTIME_LEAF) or normalized.endswith(
        "/" + VOICE_RUNTIME_LEAF.replace(os.sep, "/")
    )


def fold_crew_home_alias(path: str, aliases: tuple[tuple[str, str, int, int], ...]) -> str:
    """*path* respelled under the canonical root when it sits under an alias root.

    The first alias in order wins. Pure string work: the identity decision was made once
    per root by the pass that recorded the alias.
    """
    for alias, canonical, _dev, _ino in aliases:
        if path == alias:
            return canonical
        if path.startswith(alias.rstrip("/") + "/"):
            return canonical.rstrip("/") + path[len(alias.rstrip("/")) :]
    return path


def window_is_a_hidden_target(path: str, hidden_dirs: Iterable[str]) -> bool:
    """Whether *path* as a private window IS one of the directories that stay hidden.

    A mask lift written as a window. Refused on every backend and at every producer,
    because nothing downstream can make it safe: the window is the masked tree.
    """
    probe = path.rstrip(os.sep)
    return any(probe == hidden.rstrip(os.sep) for hidden in hidden_dirs)


def window_contains_a_hidden_target(path: str, hidden_dirs: Iterable[str]) -> bool:
    """Whether *path* as a private window would hold a directory that stays hidden.

    Unlike the EQUALS case this one is an ORDERING problem rather than a contradiction:
    the window is re-bound read-write over the tree, so a nested mask applied BEFORE
    that bind lands on the path the window then shadows, and the leaf comes back with
    it. A backend that can re-apply the nested mask AFTER binding the window -- the
    Linux launcher does, from a descriptor it already holds -- keeps the leaf hidden and
    the rest of the window live. A backend that expresses masks as path rules with no
    ordering it controls cannot, so there it stays refused.

    This is why the question is asked of the whole mask set rather than of the one
    parent a window matched: an entry can be a proper descendant of one hidden tree
    while being an ancestor of another hidden leaf inside it -- ``apps/meetings/data``
    under a masked ``apps`` tree holds the masked ``apps/meetings/data/edits`` -- and a
    per-parent test accepts it on the strength of the first relationship.
    """
    probe = path.rstrip(os.sep)
    return any(hidden.rstrip(os.sep).startswith(probe + os.sep) for hidden in hidden_dirs)


#: The log record a refused private window becomes. NEITHER path is named: the mask
#: set's entries name credential and authorization stores, so logging them records the
#: layout of exactly what the set exists to hide. The refusal is deterministic and
#: reproducible from the caller's own arguments.
WINDOW_REFUSAL = (
    "SECURITY: not opening a private window that is or contains a masked "
    "directory -- a window is re-bound read-write over the mask, so that "
    "path stays masked for this spawn. Every other window and the spawn "
    "itself are unaffected."
)


def private_windows(
    extra_private_dirs: tuple[str, ...],
    hidden_dirs: list[str],
    *,
    remasks_contained_targets: bool = False,
    cwd: str | None = None,
) -> tuple[list[str], list[Refusal]]:
    """The ``extra_private_dirs`` entries that name a PROPER descendant of a hidden tree.

    A private window is the one directory a spawn keeps inside a masked tree -- its own
    scratch under the masked scratch root. Unlike ``extra_visible_dirs`` it never lifts
    the parent's mask: siblings stay hidden, only the window is re-exposed (read-write,
    it is the process's own). An entry that is not inside a hidden tree needs no window
    and is dropped. Lexical, like every other path rule here.

    An entry that EQUALS a hidden target is always refused: the window IS the masked
    tree. An entry that CONTAINS one is refused UNLESS the caller re-applies the nested
    mask after binding the window (*remasks_contained_targets*). Refusing is the
    fail-closed direction: the window is withheld and the parent's mask keeps covering
    the path. Returns the deduplicated windows and one refusal per refused entry.
    """
    windows: list[str] = []
    refusals: list[Refusal] = []
    for raw in extra_private_dirs:
        path = absolute(raw, cwd)
        refused = window_is_a_hidden_target(path, hidden_dirs) or (
            not remasks_contained_targets and window_contains_a_hidden_target(path, hidden_dirs)
        )
        if refused:
            refusals.append(Refusal("private-window", WINDOW_REFUSAL))
            continue
        for parent in hidden_dirs:
            if path.startswith(parent.rstrip(os.sep) + os.sep):
                windows.append(path)
                break
    return list(dict.fromkeys(windows)), refusals


READONLY_WINDOW_REFUSAL = (
    "SECURITY: not opening a read-only window inside or holding a tier mask, or over or under a "
    "private window -- that path stays masked for this spawn. Every other window and "
    "the spawn itself are unaffected."
)


def readonly_windows(
    requested: tuple[str, ...],
    caller_masks: list[str],
    tier_masks: list[str],
    private: list[str],
    *,
    remasks_contained_targets: bool,
    cwd: str | None = None,
) -> tuple[list[str], list[Refusal]]:
    """The ``extra_readonly_windows`` entries that may open: inside a caller's own mask only.

    On top of :func:`private_windows`' rules, a read-only window is refused when it sits
    in or holds a TIER mask, even one a caller also named: a caller narrows what it hid
    itself and never re-opens a credential home the tier hides. The tier's resolved
    spellings count too. It is also refused when it
    holds or sits in a private window, because the writable window's allow would cover
    it (Seatbelt) or the two binds would shadow each other (Linux). Refusing keeps the
    path masked, the fail-closed direction.
    """
    windows, refusals = private_windows(
        requested, caller_masks, remasks_contained_targets=remasks_contained_targets, cwd=cwd
    )
    kept: list[str] = []
    for window in windows:
        if any(
            path_within(window, mask) or path_within(mask, window) for mask in tier_masks
        ) or any(path_within(window, other) or path_within(other, window) for other in private):
            refusals.append(Refusal("private-window", READONLY_WINDOW_REFUSAL))
            continue
        kept.append(window)
    # Outermost read-only binds already expose their descendants read-only; nested
    # placeholders can collide when the launcher creates them in the stand-in.
    kept = [
        window
        for window in kept
        if not any(window != other and path_within(window, other) for other in kept)
    ]
    return kept, refusals


def window_ancestors(target: str, windows: list[str]) -> list[str]:
    """Every directory from masked *target* down to each window's parent.

    These are the path components ``realpath`` must ``lstat`` to reach a window, all of
    them inside the mask. An exposed file is reached the same way, so its entries take
    this too. Lexical.
    """
    root = target.rstrip("/")
    ancestors: list[str] = []
    for window in windows:
        parent = os.path.dirname(window.rstrip("/"))
        while parent.startswith(root + "/"):
            ancestors.append(parent)
            parent = os.path.dirname(parent)
        ancestors.append(root)
    return list(dict.fromkeys(ancestors))


def path_within(path: str, parent: str) -> bool:
    """Whether *path* equals *parent* or lies inside it (lexical, normalized)."""
    parent_normalized = os.path.normpath(parent)
    if path == parent_normalized:
        return True
    prefix = parent_normalized.rstrip(os.sep) + os.sep
    return path.startswith(prefix)


#: The log records a refused write carve-out becomes.
CARVEOUT_NOT_ABSOLUTE = "SECURITY: refusing sandbox write carve-out %r: not an absolute path"
CARVEOUT_NOT_A_DIRECTORY = (
    "SECURITY: refusing sandbox write carve-out %r: not an existing " "real directory"
)
CARVEOUT_REFUSED = "SECURITY: refusing sandbox write carve-out %r: %s"

#: The log records a refused ``agent.sandbox_readonly_paths`` entry becomes.
OPERATOR_READONLY_NOT_ABSOLUTE = (
    "SECURITY: ignoring agent.sandbox_readonly_paths entry %r: not an absolute path"
)
OPERATOR_READONLY_NOT_A_DIRECTORY = (
    "SECURITY: ignoring agent.sandbox_readonly_paths entry %r: not an existing directory"
)
OPERATOR_READONLY_REFUSED = "SECURITY: ignoring agent.sandbox_readonly_paths entry %r: %s"
#: The log records a refused ``agent.sandbox_readonly_exceptions`` entry becomes.
OPERATOR_EXCEPTION_NOT_ABSOLUTE = (
    "SECURITY: ignoring agent.sandbox_readonly_exceptions entry %r: not an absolute path"
)
OPERATOR_EXCEPTION_NOT_A_DIRECTORY = (
    "SECURITY: ignoring agent.sandbox_readonly_exceptions entry %r: not an existing "
    "real directory"
)
OPERATOR_EXCEPTION_REFUSED = "SECURITY: ignoring agent.sandbox_readonly_exceptions entry %r: %s"


def writable_carveouts(
    extra_writable_dirs: tuple[str, ...],
    probes: Mapping[str, CarveoutProbe],
    *,
    subtree_guards: list[str],
    literal_guards: list[str],
    carveable_parents: list[str],
    parent_label: str = "carveable runtime parent",
    strictly_inside: bool = False,
    messages: tuple[str, str, str] = (
        CARVEOUT_NOT_ABSOLUTE,
        CARVEOUT_NOT_A_DIRECTORY,
        CARVEOUT_REFUSED,
    ),
) -> tuple[list[str], list[Refusal]]:
    """Validate write carve-outs against the sandbox's own seals.

    ``extra_writable_dirs`` is NOT general-purpose: it exists for a caller that hands a
    child its OWN self-derived directory INSIDE the sealed runtime parent
    (``<data home>/run``) and needs that one directory writable, or, for the registry
    installer, the ONE app checkout directly under the sealed ``app-sources`` root
    (:func:`installer_carveable_parents`). The uses are:

    * ``run/t/<probe>`` -- the MCP probe's private ``TMPDIR``;
    * the npm resolver's private install prefix (``mcp_gateway.resolve_once``);
    * ``run/decisions/<id>`` -- the local decision runtime's own work dir
      (``decisions.local_runtime.WORK_SUBDIR``), holding the preset's uv environment
      and ``server.log``; the sandboxed uv and the model server both write there, and
      it cannot live under ``models`` because that leaf is READONLY and a private
      window opens only inside a HIDDEN tree.

    Everything else stays sealed.

    Both renderers apply a carve-out with override semantics (Seatbelt is
    last-match-wins; the launcher remounts a fresh bind read-write), so an unvalidated
    path would re-open whatever it covers. Each candidate is checked in BOTH its lexical
    and canonical spelling against every seal the plan emits:

    * it must lie inside a ``carveable_parents`` entry -- the runtime parent's write
      seal and the installer's ``app-sources`` root are the ONLY seals this parameter
      may punch through;
    * no guard (``subtree_guards`` -- read-hidden trees, read-only ceilings, the voice
      runtime -- or ``literal_guards`` -- sealed single files, rename guards) may equal
      the carve-out or live inside it, since the override would re-open that guard;
    * it may not sit inside a non-carveable subtree guard, so a read-hidden tree can
      never grow a writable window.

    A candidate that fails any check is SKIPPED with a refusal rather than raising:
    callers treat temp containment as fail-open hygiene, and a refused carve-out
    degrades to the sealed behavior instead of blocking the spawn. Comparisons are
    LEXICAL and case-sensitive, so this is a backstop for self-derived paths, not a
    boundary for hostile input. *probes* hold the host's ``realpath`` / ``isdir`` answer
    for each absolute candidate. Returns the deduplicated approved spellings.

    :func:`operator_readonly_layer` reuses these checks for the operator's write
    exceptions: its ``carveable_parents`` are the operator's own read-only directories,
    *parent_label* and *messages* name the config keys in the refusals, and
    *strictly_inside* refuses an exception that equals its parent, which would only
    cancel that read-only entry.
    """
    not_absolute, not_a_directory, refused = messages
    carveable = [os.path.normpath(path) for path in carveable_parents]
    subtree = [os.path.normpath(path) for path in subtree_guards]
    literals = [os.path.normpath(path) for path in literal_guards]
    carveable_set = set(carveable)
    approved: list[str] = []
    refusals: list[Refusal] = []
    for raw in extra_writable_dirs:
        if not raw or not os.path.isabs(raw):
            refusals.append(Refusal("carve-out", not_absolute, (raw,)))
            continue
        probe = probes[raw]
        spellings = list(dict.fromkeys((probe.lexical, probe.canonical)))
        if not probe.is_dir:
            refusals.append(Refusal("carve-out", not_a_directory, (raw,)))
            continue
        refusal: str | None = None
        for spelling in spellings:
            if not any(path_within(spelling, parent) for parent in carveable):
                refusal = f"{spelling!r} is outside every {parent_label}"
                break
            if strictly_inside and spelling in carveable_set:
                refusal = f"{spelling!r} is itself a read-only entry, not a directory inside one"
                break
            for guard in subtree + literals:
                if path_within(guard, spelling):
                    refusal = f"sealed path {guard!r} would be re-opened by it"
                    break
            if refusal:
                break
            for guard in subtree:
                if guard not in carveable_set and path_within(spelling, guard):
                    refusal = f"it lies inside sealed subtree {guard!r}"
                    break
            if refusal:
                break
        if refusal:
            refusals.append(Refusal("carve-out", refused, (raw, refusal)))
            continue
        approved.extend(spellings)
    return list(dict.fromkeys(approved)), refusals


#: The sealed crew-home leaf the registry installer writes into: the one read-only
#: entry that may hold a write carve-out for a single checkout (see
#: :func:`writable_carveouts`).
INSTALLER_CARVEABLE_LEAF = "app-sources"


def installer_carveable_parents(readonly: Iterable[str]) -> list[str]:
    """The sealed app-checkout roots among *readonly*, at every spelling it holds.

    The registry installer's sandboxed git, build and install-script steps write ONE
    checkout under it, so that checkout may be re-opened read-write while the others
    stay sealed. The root itself is a guard, so it is never re-opened, and every other
    read-only entry stays a hard seal.
    """
    return [
        p for p in readonly if os.path.basename(os.path.normpath(p)) == INSTALLER_CARVEABLE_LEAF
    ]


def stand_in_roots(uid: int) -> list[str]:
    """The tmpfs roots the namespace launcher may create its mask stand-ins under."""
    return [user_runtime_root(uid), "/dev/shm"]


def path_ancestor_guards(paths: Iterable[str]) -> list[str]:
    """Each of *paths* and every ancestor of it below the filesystem root, once each.

    A climb stops at the first entry already listed: the climb that listed it went on to
    the root, so every ancestor above it is listed too, in the same order. Callers pass
    many paths under the same few parents.
    """
    guards: dict[str, None] = {}
    for item in paths:
        current = os.path.normpath(item)
        while current not in guards:
            parent = os.path.dirname(current)
            if parent == current:
                break
            guards[current] = None
            current = parent
    return list(guards)


def _outside_app_data(paths: Iterable[str], app_data_dirs: tuple[str, ...]) -> list[str]:
    """*paths* less those strictly inside an app's ``data/``: only that app's own leaf sits
    there (``app_tree_layer``), and both renderers apply it after the operator layer.
    """
    return [p for p in paths if not any(p != d and path_within(p, d) for d in app_data_dirs)]


def accepted_readonly_probes(
    readonly_probes: Iterable[CarveoutProbe], protected_roots: Iterable[str]
) -> tuple[list[CarveoutProbe], list[Refusal]]:
    """The read-only entries :func:`operator_readonly_layer` applies, and its refusals."""
    accepted: list[CarveoutProbe] = []
    refusals: list[Refusal] = []
    roots = [os.path.normpath(root) for root in protected_roots]
    for probe in readonly_probes:
        if not probe.raw or not os.path.isabs(probe.lexical):
            refusals.append(Refusal("operator", OPERATOR_READONLY_NOT_ABSOLUTE, (probe.raw,)))
            continue
        if not probe.is_dir:
            refusals.append(Refusal("operator", OPERATOR_READONLY_NOT_A_DIRECTORY, (probe.raw,)))
            continue
        refusal: str | None = None
        for spelling in dict.fromkeys((probe.lexical, probe.canonical)):
            if spelling == os.sep:
                refusal = "the whole filesystem cannot be made read-only; name a narrower directory"
                break
            held = next((root for root in roots if path_within(root, spelling)), None)
            if held is not None:
                refusal = f"it holds {held!r}, where the sandbox places its masks"
                break
        if refusal:
            refusals.append(Refusal("operator", OPERATOR_READONLY_REFUSED, (probe.raw, refusal)))
            continue
        accepted.append(probe)
    return accepted, refusals


def operator_readonly_layer(
    readonly_probes: tuple[CarveoutProbe, ...],
    exception_probes: tuple[CarveoutProbe, ...],
    *,
    crew_subtree_guards: list[str],
    crew_literal_guards: list[str],
    protected_roots: list[str],
    canonical_only: bool,
) -> tuple[list[str], list[str], list[Refusal]]:
    """The operator's read-only directories and the write exceptions inside them.

    ``agent.sandbox_readonly_paths`` names directories the agent may read but never
    write, and ``agent.sandbox_readonly_exceptions`` names directories inside those
    that stay writable -- e.g. ``/mnt/c`` read-only with ``/mnt/c/Users/<me>/Documents``
    writable. Both keys live in the operator's ``config.json``, which is itself a
    READONLY crew leaf, so the agent cannot edit its own boundary. The layer only ever
    REMOVES write access the agent had before: an exception re-opens nothing but a
    part of the operator's own read-only directory.

    Crew rules always win. Both renderers apply this layer before every crew mask,
    seal and carve-out, so a crew rule placed later covers whatever the layer did; the
    checks here refuse, with a log line, the entries that would conflict anyway:

    * a read-only entry that is not an absolute existing directory, that is ``/``
      (a whole-filesystem allowlist is a different feature), or that contains a
      *protected_roots* entry (the namespace launcher's stand-in roots, which every
      mask is created under);
    * an exception outside every accepted read-only entry, equal to one, or holding
      or lying inside a crew guard (:func:`writable_carveouts`). A read-only entry that
      IS a crew guard opens no exception, because an exception inside it would re-open
      that guard.

    *canonical_only* is the namespace launcher's view: a bind mount follows the name,
    so the canonical spelling is the one directory either name reaches. Seatbelt
    matches paths, so it keeps both spellings. Returns ``(readonly, writable,
    refusals)``.
    """
    accepted, refusals = accepted_readonly_probes(readonly_probes, protected_roots)
    readonly: list[str] = []
    validated: list[str] = []
    for probe in accepted:
        spellings = list(dict.fromkeys((probe.lexical, probe.canonical)))
        readonly.extend([probe.canonical] if canonical_only else spellings)
        validated.extend(spellings)
    readonly = list(dict.fromkeys(readonly))
    guards = {os.path.normpath(path) for path in crew_subtree_guards}
    carveable = [path for path in dict.fromkeys(validated) if path not in guards]
    probes = {probe.raw: probe for probe in exception_probes}
    # An exception reached through a symlink below its read-only entry is refused: the
    # agent can write the exception's own name, so it can swap the directory for a link
    # to a read-only sibling, and the next plan would then re-open that sibling. Only
    # the part BELOW the entry is judged, so an entry under a symlinked root (``/tmp``
    # on macOS) still accepts the exceptions inside it. Pick the deepest entry holding
    # it, through either spelling, so an entry named through a link still judges an
    # exception named by its real path.
    linked: list[Refusal] = []
    for raw, probe in list(probes.items()):
        holder, spelled = max(
            (
                (entry, spelling)
                for entry in accepted
                for spelling in dict.fromkeys((entry.lexical, entry.canonical))
                if path_within(probe.lexical, spelling) and spelling != probe.lexical
            ),
            key=lambda pair: len(pair[1]),
            default=(None, ""),
        )
        if holder is None:
            continue
        below = os.path.relpath(probe.lexical, spelled)
        if os.path.normpath(os.path.join(holder.canonical, below)) != probe.canonical:
            del probes[raw]
            linked.append(
                Refusal(
                    "operator",
                    OPERATOR_EXCEPTION_REFUSED,
                    (raw, f"it passes through a symbolic link below {holder.raw!r}"),
                )
            )
    # Validated in both spellings even where only the canonical one is applied, so a
    # crew guard named through either spelling is caught.
    approved, exception_refusals = writable_carveouts(
        tuple(probes),
        probes,
        subtree_guards=crew_subtree_guards,
        literal_guards=crew_literal_guards,
        carveable_parents=carveable,
        parent_label="agent.sandbox_readonly_paths entry the sandbox applies",
        strictly_inside=True,
        messages=(
            OPERATOR_EXCEPTION_NOT_ABSOLUTE,
            OPERATOR_EXCEPTION_NOT_A_DIRECTORY,
            OPERATOR_EXCEPTION_REFUSED,
        ),
    )
    if canonical_only:
        kept = set(approved)
        approved = list(dict.fromkeys(p.canonical for p in probes.values() if p.canonical in kept))
    return readonly, approved, refusals + linked + exception_refusals


def scrub_prefixes(base: list[str], forward_ssh_auth_sock: bool) -> list[str]:
    """Filter the ``SSH_AUTH_SOCK`` prefix out of *base* when the forward is on.

    The forward decision arrives already resolved, threaded from the agent spawn path
    only, so a generic launcher defaults it off and still scrubs the socket. It filters
    the exact literal ``"SSH_AUTH_SOCK"`` and nothing else, so the opt-in can never widen
    into a general environment passthrough. *base* is returned unchanged, never mutated,
    when the forward is off.
    """
    if not forward_ssh_auth_sock:
        return base
    return [p for p in base if p != "SSH_AUTH_SOCK"]


def pod_home_targets(
    dirs: tuple[str, ...],
    home: str,
    os_home: str | None,
    grant_store_leaves: frozenset[str],
    masked_subleaves: tuple[str, ...],
) -> list[str]:
    """The tier's directory list re-anchored under a pod child's REMAPPED home.

    A pod's kiro-cli child gets a pod-owned ``HOME`` (``KIROCREW_OS_HOME``) so its OAuth
    grants die with the pod, and every tier entry is ``$HOME``-relative against the
    GATEWAY's home -- so none of them named the remapped tree. Computing it here makes
    the mask correct for every caller regardless of when the remap runs.

    One leaf is deliberately NOT re-anchored: the pod's own grant store
    (*grant_store_leaves*, ``.aws``). The pod's child writes its OWN MCP OAuth grants
    there, and bind-masking it empty would discard every grant the pod mints. So that
    carving out the grant store does not also expose the file-credential leg,
    *masked_subleaves* (``.aws/config``, ``.aws/credentials``, ``.aws/cli``) are
    re-anchored in addition, and only for a tier that masks the grant store at all.

    Returns only paths that DIFFER from the ``$HOME``-relative spelling, so the default
    layout gains no duplicate rule; ``[]`` outside a pod. ``normpath``, never
    ``realpath``. What the carve-out leaves readable, and why it is accepted, is recorded
    on ``sandbox._pod_os_home_targets``, which reads the pod environment for this rule.
    """
    if not os_home:
        return []
    out: list[str] = []
    carved = grant_store_leaves.intersection(dirs)
    leaves = (*dirs, *(masked_subleaves if carved else ()))
    for leaf in leaves:
        if leaf in carved:
            continue
        relocated = os.path.normpath(os.path.join(os_home, leaf))
        default = os.path.normpath(os.path.join(home, leaf))
        if relocated != default:
            out.append(relocated)
    return out


# --------------------------------------------------------------------------- #
# The planner.
# --------------------------------------------------------------------------- #


def _tier_dirs(request: SandboxRequest, host: PlanHost, caps: RendererCapabilities) -> list[str]:
    """The tier's directory list, minus what this renderer must leave visible in cc."""
    if request.tier == "cc" and caps.cc_unmaskable_dirs:
        return [d for d in host.tier_dirs if d not in caps.cc_unmaskable_dirs]
    return list(host.tier_dirs)


def _mask_sources(dirs: list[str], host: PlanHost) -> list[str]:
    """Every tier- and host-derived masked tree, in rule order.

    The tier list under ``$HOME``, then the same list re-anchored under a pod's
    remapped home, the relocated governance cache and crew-home leaves, the md-notebook
    state directories a planted link degraded, the voice runtime, and the tool stores
    their own variables moved out from under the list.
    """
    return (
        [os.path.join(host.home, d) for d in dirs]
        + pod_home_targets(
            tuple(dirs),
            host.home,
            host.pod_os_home,
            host.pod_grant_store_leaves,
            host.pod_masked_subleaves,
        )
        + list(host.relocated_policy_cache_dirs)
        + list(host.relocated_crew_hidden)
        + list(host.md_notebook_degraded_dirs)
        + list(host.voice_runtime_roots)
        + list(host.moved_store_dirs)
    )


def _env_scrub_prefixes(request: SandboxRequest, host: PlanHost) -> list[str]:
    """The environment prefixes the launcher scrubs before it execs the agent."""
    prefixes = list(host.sensitive_env_prefixes)
    if request.tier in ("cc", "strict"):
        # Agent subprocesses must not read channel credentials through os.environ: the
        # file mask of the data home's .env hides them on disk, and the config loader
        # seeds them into os.environ for trusted children only.
        prefixes = prefixes + list(host.agent_denied_env_keys)
    if request.strip_python_env:
        # A foreign Python subprocess must not inherit this runtime's interpreter env.
        prefixes = prefixes + list(host.python_env_prefixes)
    return scrub_prefixes(prefixes, request.forward_ssh_auth_sock)


def _visible_lifts(path: str, visible: tuple[str, ...], cwd: str) -> tuple[str, ...]:
    """The *visible* entries at or below *path*, which lift its mask."""
    return tuple(v for v in visible if hidden_path_contains_visible_path(path, (v,), cwd))


def plan_confinement(request: SandboxRequest, host: PlanHost) -> ConfinementPlan:
    """Decide what *request* masks, seals and re-opens on *host*.

    Pure and deterministic: the same pair gives the same plan, and nothing outside the
    arguments is read. Two properties hold whatever the caller passes in
    ``extra_visible_dirs``: the governance cache and the crew-home ceilings stay
    read-only, and every mask that list lifts is recorded in
    :attr:`ConfinementPlan.cancellations`. Raises ``KeyError`` for an unknown backend.
    """
    caps = CAPABILITIES[request.backend]
    return _PLANNERS[request.backend](request, host, caps)


def _namespace_plan(
    request: SandboxRequest, host: PlanHost, caps: RendererCapabilities
) -> ConfinementPlan:
    """The plan the Linux namespace launcher renders: one mask list, bind-masked.

    The caller's ``extra_hidden_dirs`` join the tier's masks as one list, which the
    launcher bind-masks alike. Every ``$HOME`` spelling of the data home reached through
    a link is folded onto the resolved spelling, so the launcher is handed one name per
    directory.
    """
    home = host.home
    tier = request.tier
    aliases = request.crew_home_aliases

    def fold(path: str) -> str:
        return fold_crew_home_alias(path, aliases)

    dirs = _tier_dirs(request, host, caps)
    files = list(host.cc_files) if tier in ("cc", "strict") else []
    tier_files = [fold(os.path.join(home, f)) for f in files]
    store_files = list(dict.fromkeys(tier_files + [fold(p) for p in host.moved_store_files]))
    expose_files = list(host.cc_expose_files) if tier == "cc" else []
    env_prefixes = _env_scrub_prefixes(request, host)
    hide_ssh = tier == "strict"
    # The service-manager directories join the tier's masks on every tier: the endpoint
    # they hold starts programs outside the sandbox whatever the tier hides.
    sources = _mask_sources(dirs, host) + list(host.session_service_dirs)
    hidden = sources + [absolute(p, host.cwd) for p in request.extra_hidden_dirs]
    origins = ["tier"] * len(sources) + ["caller"] * len(request.extra_hidden_dirs)
    # One name per directory: every path under a ``$HOME`` spelling of the data home
    # reached through a link is respelled under the resolved root, which is how the
    # pre-spawn passes already spell the leaves they record. The carve-out and window
    # spellings go through the same fold, so a caller naming the alias spelling still
    # lifts or re-opens what it asked for.
    hidden = [fold(path) for path in hidden]
    visible = tuple(fold(absolute(path, host.cwd)) for path in request.extra_visible_dirs)
    private = tuple(fold(path) for path in request.extra_private_dirs)
    private_ids = tuple((fold(p), dev, ino) for p, dev, ino in request.extra_private_dir_ids)
    hidden_ids = tuple((fold(p), dev, ino) for p, dev, ino in request.extra_hidden_dir_ids)
    writable_in = tuple(fold(path) for path in request.extra_writable_dirs)
    required_in = tuple(fold(path) for path in request.required_mask_targets)
    unhidden = [
        path for path in hidden if hidden_path_contains_visible_path(path, visible, host.cwd)
    ]
    kept = [path for path in hidden if path not in unhidden]
    sealed_around_windows = {fold(path) for path in host.sealed_mask_dirs}
    masks = tuple(
        Mask(
            path=path,
            origin=origin,
            seal_readonly=request.seal_hidden_dirs and origin == "caller",
            seal_around_windows=path in sealed_around_windows,
            cancelled=path in unhidden,
            read_only_when_cancelled=path in unhidden and is_policy_cache_dir(path),
        )
        for path, origin in zip(hidden, origins)
    )
    cancellations = tuple(
        Cancellation(
            path=path,
            by=_visible_lifts(path, visible, host.cwd),
            read_only=is_policy_cache_dir(path),
        )
        for path in dict.fromkeys(unhidden)
    )
    # The governance cache is READ-ONLY whenever it is exposed at all, a property of the
    # directory rather than of the caller's request: a lift otherwise cancels the whole
    # rule set, and the one caller that legitimately reads the ceiling would get WRITE
    # with it. The metadata records the source the next boot trusts, so a process that
    # can rewrite it picks the ceiling for every later boot.
    readonly = [path for path in unhidden if is_policy_cache_dir(path)]
    # ``run`` stays readable because it holds the launcher, and sealing both of its
    # spellings stops an agent renaming the hidden voice runtime out from under the
    # path-based rule.
    readonly.extend(host.voice_runtime_parents)
    # The crew data home's ceilings: read-only rather than hidden, because in-sandbox
    # code resolves them and an absent ceiling reads as the permissive standalone
    # default -- masking one would REMOVE it.
    readonly.extend(
        fold(os.path.join(home, target))
        for target in host.crew_readonly_targets
        if fold(os.path.join(home, target)) not in kept
    )
    # A relocated data home escapes every ``$HOME``-relative rule above.
    readonly.extend(path for path in host.relocated_crew_readonly if path not in kept)
    # Same relocation hole for the kiro agents tree (fork governance's specs).
    readonly.extend(path for path in host.kiro_agents_targets if path not in kept)
    # The Bot records the gateway's approval gates read: held limits, revoked approvals.
    readonly.extend(path for path in host.mate_ledger_targets if path not in kept)
    # The gateway's own packaged install tree: what it executes on its next start. Not
    # liftable by ``extra_visible_dirs`` (that list lifts masks, never seals), and the
    # updater that legitimately writes it runs in the gateway process, unwrapped.
    readonly.extend(path for path in host.install_root_targets if path not in kept)
    # The seals an operator's write exception is refused for holding: every one above,
    # and not the git control files below (:attr:`PlanHost.git_control_readonly`).
    exception_guards = list(readonly)
    # The gateway's own checkouts' git control files: the gateway runs git there
    # itself, unsandboxed, and git executes what they name.
    readonly.extend(path for path in host.git_control_readonly if path not in kept)
    # The launcher re-applies a mask nested inside a private window after binding the
    # window, from a descriptor it already holds, so such a window is admitted here.
    windows, window_refusals = private_windows(
        private, kept, remasks_contained_targets=True, cwd=host.cwd
    )
    # A read-only window opens only inside a CALLER's own mask, never in a tier mask
    # and never over or under a private window (:func:`readonly_windows`).
    caller_kept = [p for p, o in zip(hidden, origins) if o == "caller" and p not in unhidden]
    ro_windows, readonly_refusals = readonly_windows(
        tuple(fold(path) for path in request.extra_readonly_windows),
        caller_kept,
        [p for p, o in zip(hidden, origins) if o == "tier"]
        + [fold(path) for path in host.mask_target_spellings],
        windows,
        remasks_contained_targets=False,
        cwd=host.cwd,
    )
    windows = list(dict.fromkeys([*windows, *ro_windows]))
    window_refusals += readonly_refusals
    runtime_parents = list(host.voice_runtime_parents)
    # ``kept + unhidden`` reconstitutes the full mask set before the visibility lift:
    # dropping ``unhidden`` would let a tree a caller re-exposed read-only grow a
    # writable window through this parameter.
    writable, carveout_refusals = writable_carveouts(
        writable_in,
        {probe.raw: probe for probe in host.carveout_probes},
        subtree_guards=kept
        + unhidden
        + [path for path in readonly if path not in set(runtime_parents)]
        + ([os.path.join(home, ".ssh")] if hide_ssh else []),
        literal_guards=store_files,
        carveable_parents=runtime_parents
        + installer_carveable_parents(readonly)
        + list(host.installer_canonical_parents),
    )
    # The operator's layer, checked against every crew rule this plan emits but the moved
    # tool stores (:attr:`PlanHost.moved_store_dirs`). The launcher applies it before them
    # all, so each crew rule lands on top of it. A file the project seal holds refuses no
    # exception, masked or not (a policy file an enforced harness's mask also hides): its
    # mask, like its seal, lands on top.
    unguarded = {*host.project_mcp_targets, *(fold(path) for path in host.moved_store_dirs)}
    operator_readonly, operator_writable, operator_refusals = operator_readonly_layer(
        host.operator_readonly_probes,
        host.operator_exception_probes,
        crew_subtree_guards=_outside_app_data(
            [path for path in kept + unhidden if path not in unguarded] + exception_guards,
            host.app_data_dirs,
        )
        + ([os.path.join(home, ".ssh")] if hide_ssh else []),
        crew_literal_guards=tier_files,
        protected_roots=stand_in_roots(host.uid),
        canonical_only=True,
    )
    expose = [(fold(os.path.join(home, f)), f.split("/")[-1]) for f in expose_files]
    # Caller re-exposures are a COPY, never the inode: strictly weaker than lifting the
    # tree with ``extra_visible_dirs``.
    expose += [(absolute(p, host.cwd), os.path.basename(p)) for p in request.extra_expose_files]
    expose += [(p, os.path.basename(p)) for p in host.store_copies if os.path.dirname(p) in kept]
    # Deduplicated: the restore loop opens each destination for WRITE after the first
    # pass made it read-only, so a repeated entry kills the spawn.
    expose = list(dict.fromkeys(expose))

    def at_or_below(path: str, folder: str) -> bool:
        path = fold(path)
        try:
            return os.path.commonpath((folder, path)) == folder
        except ValueError:
            return False

    # A plain read-only self-bind over another read-only self-bind changes no access.
    # Those seals and the launcher-created parent pins are not counted: the folder seal
    # may hide them, but it hides no mount whose loss changes access.
    sandbox_mounts = (
        *(mask.path for mask in masks if not mask.cancelled),
        *windows,
        *writable,
        *operator_readonly,
        *operator_writable,
        *store_files,
        *(destination for destination, _name in expose),
        *host.session_bus_sockets,
    )
    broken_hook_folders: list[tuple[str, str, str]] = []
    for name, candidate in host.broken_hook_folders:
        folder = fold(candidate)
        if host.host_mount_points is None:
            reason = "the host mount table could not be read"
        elif any(at_or_below(point, folder) for point in host.host_mount_points):
            reason = "a filesystem is mounted at or below it"
        elif any(at_or_below(mount, folder) for mount in sandbox_mounts):
            reason = "the sandbox places a mount at or below it"
        elif any(at_or_below(folder, mount) for mount in (*windows, *writable, *operator_writable)):
            # A write carve-out is bound after the seal without its submounts, so one
            # at or above the folder would hide the seal. Every writable mount above
            # the folder is counted alike.
            reason = "a writable sandbox mount covers it"
        else:
            reason = ""
            if folder not in kept and folder not in readonly:
                readonly.append(folder)
        broken_hook_folders.append((name, folder, reason))
    # A target nested under a directory the launcher masks EARLIER is legitimately
    # absent by the time it is pinned, because its parent's empty mask covers it; only a
    # name that moved is a race. Subtracted by string, never by asking the filesystem.
    masked_ancestors = [d.rstrip("/") + "/" for d in dict.fromkeys(kept)]
    required = sorted(
        {
            target
            for target in dict.fromkeys(required_in)
            if not any(target.startswith(parent) for parent in masked_ancestors)
        }
    )
    occupants = {
        name: tuple(ident)
        for name, ident in sorted((fold(n), i) for n, i in request.mask_occupants)
    }
    identities = NamespaceIdentities(
        hidden_dir_ids={path: (dev, ino) for path, dev, ino in hidden_ids},
        private_dir_ids={path: (dev, ino) for path, dev, ino in private_ids},
        alias_credential_ids=tuple(dict.fromkeys(request.extra_alias_credential_ids)),
        fail_closed_file_masks=tuple(
            (fold(path), dev, ino)
            for path, dev, ino in dict.fromkeys(request.fail_closed_file_masks)
        ),
        required_mask_targets=tuple(required),
        mask_occupants=occupants,
        crew_home_aliases=tuple(request.crew_home_aliases),
        published_file_record=(
            (
                request.published_file_record[0],
                request.published_file_record[1],
                tuple(dict.fromkeys(fold(n) for n in request.published_file_record[2])),
            )
            if request.published_file_record
            else ()
        ),
    )
    return ConfinementPlan(
        backend=request.backend,
        tier=tier,
        home=home,
        masks=masks,
        readonly=tuple(
            dict.fromkeys((*readonly, *(p for p in host.project_mcp_targets if p not in kept)))
        ),
        runtime_parents=tuple(runtime_parents),
        runtime_ancestor_guards=tuple(
            dict.fromkeys(
                (
                    *host.readonly_ancestor_guards,
                    *host.project_ancestor_guards,
                    *(
                        fold(guard)
                        for guard in host.caller_ancestor_guards
                        if any(
                            m.origin == "caller"
                            and not m.cancelled
                            and m.path.startswith(fold(guard).rstrip("/") + "/")
                            for m in masks
                        )
                    ),
                    *(
                        pin
                        for entry, pins in host.operator_parent_pins
                        if entry in operator_readonly
                        for pin in pins
                    ),
                )
            )
        ),
        files=tuple(store_files),
        expose=tuple(expose),
        windows=tuple(windows),
        readonly_windows=tuple(ro_windows),
        writable=tuple(writable),
        hide_ssh=hide_ssh,
        ssh_dir=os.path.join(home, ".ssh"),
        ssh_known_hosts=os.path.join(home, ".ssh", "known_hosts"),
        env_scrub_prefixes=tuple(env_prefixes),
        unreadable_mask_leaves=tuple(sorted(host.unreadable_mask_leaves)),
        ssh_accept_new=host.ssh_accept_new,
        runtime_dir_durable=host.runtime_dir_durable,
        uid=host.uid,
        gid=host.gid,
        identities=identities,
        cancellations=cancellations,
        refusals=tuple(window_refusals + carveout_refusals + operator_refusals),
        exec_cwd=request.exec_cwd,
        config_file_display=host.config_file_display,
        operator_readonly=tuple(operator_readonly),
        operator_writable=tuple(operator_writable),
        app_data_open=tuple(d for d in operator_writable if d in host.app_data_dirs),
        mask_parent_pins=host.mask_parent_pins,
        bus_sockets=tuple(dict.fromkeys(host.session_bus_sockets)),
        session_services_kept=host.session_services_kept,
        tmux_tmpdir=host.tmux_tmpdir,
        broken_hook_folders=tuple(broken_hook_folders),
    )


def _seatbelt_plan(
    request: SandboxRequest, host: PlanHost, caps: RendererCapabilities
) -> ConfinementPlan:
    """The plan the Seatbelt profile renders: the tier's masks, then the caller's.

    Seatbelt rules are path rules, so both spellings of an aliased data home are kept,
    and the caller's masks are their own rule sets after the tier's, denying every
    direction. A private window inside a masked tree survives a visibility lift of that
    tree (the narrower answer wins), and a visibility lift never reaches the voice
    runtime.
    """
    home = host.home
    tier = request.tier
    sep = os.sep
    dirs = _tier_dirs(request, host, caps)
    files = list(host.cc_files) if tier in ("cc", "strict") else []
    expose_files = list(host.cc_expose_files) if tier == "cc" else []
    # One set for the tier's and the caller's exposed files: under ``strict`` the tier
    # already denies ``.aws``, and a narrower deny emitted later cannot cancel an
    # earlier one -- Seatbelt is deny-wins across deny rules.
    expose_abs = {os.path.join(home, f) for f in expose_files}
    extra_expose_abs = {absolute(p, host.cwd) for p in request.extra_expose_files}
    expose_abs |= extra_expose_abs
    crew_hidden = {os.path.join(home, rel) for rel in host.crew_hidden_dirs}
    crew_hidden.update(host.relocated_crew_hidden)
    visible = request.extra_visible_dirs
    masked_targets = _mask_sources(dirs, host)
    # The tier list's credential trees that also take an unlink deny, in each spelling
    # their read deny uses (``$HOME`` and a pod's remapped home): every entry but the
    # exempt ones and the crew-home leaves (``crew_hidden_dirs``), which have their own seals.
    # The moved tool-store folders take it too: no folder row moves an exempt entry.
    held_dirs = tuple(
        d
        for d in dirs
        if d not in host.unlink_exempt_dirs and os.path.join(home, d) not in crew_hidden
    )
    unlink_held = {os.path.join(home, d) for d in held_dirs}
    unlink_held.update(
        pod_home_targets(
            held_dirs,
            home,
            host.pod_os_home,
            host.pod_grant_store_leaves,
            host.pod_masked_subleaves,
        )
    )
    unlink_held.update(host.moved_store_dirs)
    # Seatbelt cannot re-apply a mask nested inside a private window -- its rules cannot
    # be ordered that way -- so a window holding a masked leaf is refused.
    windows_for, window_refusals = private_windows(
        request.extra_private_dirs,
        masked_targets,
        remasks_contained_targets=False,
        cwd=host.cwd,
    )
    masks: list[Mask] = []
    cancellations: list[Cancellation] = []
    for target in masked_targets:
        windows = [w for w in windows_for if w.startswith(target.rstrip("/") + "/")]
        if windows:
            masks.append(
                Mask(
                    path=target,
                    origin="tier",
                    windows=tuple(windows),
                    window_ancestors=tuple(window_ancestors(target, windows)),
                )
            )
            continue
        lifts_voice = not is_voice_runtime_dir(target)
        if hidden_path_contains_visible_path(target, visible, host.cwd) and lifts_voice:
            sealed = is_policy_cache_dir(target)
            masks.append(
                Mask(path=target, origin="tier", cancelled=True, read_only_when_cancelled=sealed)
            )
            cancellations.append(
                Cancellation(target, _visible_lifts(target, visible, host.cwd), sealed)
            )
            continue
        is_crew_secret = target in crew_hidden
        carve = (
            *expose_abs,
            *(host.moved_store_exposed if target in host.moved_store_dirs else ()),
        )
        exposed = sorted({f for f in carve if f.startswith(target + "/")})
        write_sealed = is_policy_cache_dir(target) or is_voice_runtime_dir(target) or is_crew_secret
        masks.append(
            Mask(
                path=target,
                origin="tier",
                exposed=tuple(exposed),
                exposed_ancestors=tuple(window_ancestors(target, exposed)) if exposed else (),
                write_sealed=write_sealed,
                literal_write_sealed=is_crew_secret,
                unlink_sealed=target in unlink_held and not write_sealed,
            )
        )
    # The seals an operator's write exception is refused for holding; the git control
    # files join the profile without that check (:attr:`PlanHost.git_control_readonly`).
    exception_guards = (
        [os.path.join(home, rel) for rel in host.crew_readonly_targets]
        + list(host.relocated_crew_readonly)
        + list(host.kiro_agents_targets)
        + list(host.mate_ledger_targets)
        + list(host.install_root_targets)
    )
    readonly = exception_guards + list(host.git_control_readonly)
    caller_targets = list(
        dict.fromkeys(absolute(path, host.cwd) for path in request.extra_hidden_dirs)
    )
    # Windows inside a CALLER's own mask, computed against the caller's targets as well,
    # so a window there survives the blanket denies of that tree. Equality is refused by
    # the window gate itself, so every entry is a PROPER descendant.
    caller_windows, caller_window_refusals = private_windows(
        request.extra_private_dirs,
        caller_targets,
        remasks_contained_targets=False,
        cwd=host.cwd,
    )
    # Read-only windows open only inside a caller's own mask, as on the namespace plan.
    ro_windows, readonly_refusals = readonly_windows(
        request.extra_readonly_windows,
        caller_targets,
        [*masked_targets, *host.mask_target_spellings],
        [*windows_for, *caller_windows],
        remasks_contained_targets=False,
        cwd=host.cwd,
    )
    caller_windows = list(dict.fromkeys([*caller_windows, *ro_windows]))
    caller_window_refusals += readonly_refusals
    for target in caller_targets:
        windows = [w for w in caller_windows if w.startswith(target.rstrip("/") + "/")]
        carved = tuple(sorted(f for f in extra_expose_abs if f.startswith(target + sep)))
        carved_ancestors = tuple(window_ancestors(target, list(carved))) if carved else ()
        if windows:
            masks.append(
                Mask(
                    path=target,
                    origin="caller",
                    windows=tuple(windows),
                    window_ancestors=tuple(window_ancestors(target, windows)),
                    exposed=carved,
                    exposed_ancestors=carved_ancestors,
                )
            )
            continue
        if hidden_path_contains_visible_path(target, visible, host.cwd):
            masks.append(Mask(path=target, origin="caller", cancelled=True))
            cancellations.append(
                Cancellation(target, _visible_lifts(target, visible, host.cwd), False)
            )
            continue
        masks.append(
            Mask(path=target, origin="caller", exposed=carved, exposed_ancestors=carved_ancestors)
        )
    hide_ssh = tier == "strict"
    launchd = (LAUNCHD_SSH_AGENT,) if hide_ssh and not request.forward_ssh_auth_sock else ()
    ssh_dir = os.path.join(home, ".ssh")
    runtime_parents = list(host.voice_runtime_parents)
    # A caller mask is a path rule here, so renaming a directory above it would reach the
    # masked file under a new name: guard each existing ancestor of a live mask the way the
    # runtime parents' are.
    live_caller = [m.path for m in masks if m.origin == "caller" and not m.cancelled]
    caller_ancestor_guards = [
        guard
        for guard in host.caller_ancestor_guards
        if any(path.startswith(guard.rstrip("/") + "/") for path in live_caller)
    ]
    ancestor_guards = list(
        dict.fromkeys(
            (
                *host.voice_runtime_ancestor_guards,
                *host.readonly_ancestor_guards,
                *caller_ancestor_guards,
            )
        )
    )
    home_files = [os.path.join(home, f) for f in files]
    store_files = list(dict.fromkeys(home_files + list(host.moved_store_files)))
    # Validated against every seal the profile emits, and emitted last: Seatbelt is
    # last-match-wins, so this allow overrides only the runtime parent's write seal.
    writable, carveout_refusals = writable_carveouts(
        request.extra_writable_dirs,
        {probe.raw: probe for probe in host.carveout_probes},
        subtree_guards=masked_targets + readonly + caller_targets + ([ssh_dir] if hide_ssh else []),
        literal_guards=ancestor_guards + store_files,
        carveable_parents=list(runtime_parents)
        + installer_carveable_parents(readonly)
        + list(host.installer_canonical_parents),
    )
    # The operator's layer is rendered FIRST and the crew rules after it, so on every
    # path both match, the later crew rule decides. Its exceptions are still checked
    # against every crew rule, including the runtime parent's write seal, but the moved
    # tool stores (:attr:`PlanHost.moved_store_dirs`). A caller mask on a file the project
    # seal holds refuses none, as on the namespace plan, and nor do the guards above it
    # that only that mask needs.
    sealed_files = set(host.project_mcp_targets)
    crew_ancestors = {*host.voice_runtime_ancestor_guards, *host.readonly_ancestor_guards}
    operator_ancestor_guards = [
        guard
        for guard in ancestor_guards
        if guard in crew_ancestors
        or any(
            path.startswith(guard.rstrip("/") + "/")
            for path in live_caller
            if path not in sealed_files
        )
    ]
    operator_readonly, operator_writable, operator_refusals = operator_readonly_layer(
        host.operator_readonly_probes,
        host.operator_exception_probes,
        crew_subtree_guards=_outside_app_data(
            [t for t in masked_targets if t not in host.moved_store_dirs] + exception_guards,
            host.app_data_dirs,
        )
        + [path for path in caller_targets if path not in sealed_files]
        + runtime_parents
        + ([ssh_dir] if hide_ssh else []),
        # A mask's ancestor at or inside an app's ``data/`` is rendered after the layer too.
        crew_literal_guards=[
            g
            for g in operator_ancestor_guards + home_files
            if not any(path_within(g, d) for d in host.app_data_dirs)
        ],
        protected_roots=[],
        canonical_only=False,
    )
    return ConfinementPlan(
        backend=request.backend,
        tier=tier,
        home=home,
        masks=tuple(masks),
        readonly=tuple(dict.fromkeys((*readonly, *host.project_mcp_targets))),
        runtime_parents=tuple(runtime_parents),
        runtime_ancestor_guards=tuple(
            dict.fromkeys((*ancestor_guards, *host.project_ancestor_guards))
        ),
        project_root_guards=host.project_root_guards,
        files=tuple(store_files),
        expose=tuple((path, os.path.basename(path)) for path in sorted(expose_abs)),
        windows=tuple(dict.fromkeys([*windows_for, *caller_windows])),
        readonly_windows=tuple(ro_windows),
        writable=tuple(writable),
        hide_ssh=hide_ssh,
        ssh_dir=ssh_dir,
        ssh_known_hosts=os.path.join(ssh_dir, "known_hosts"),
        env_scrub_prefixes=(),
        unreadable_mask_leaves=(),
        ssh_accept_new=False,
        runtime_dir_durable=False,
        uid=host.uid,
        gid=host.gid,
        identities=NamespaceIdentities(),
        cancellations=tuple(cancellations),
        refusals=tuple(
            window_refusals + caller_window_refusals + carveout_refusals + operator_refusals
        ),
        denied_socket_patterns=host.denied_socket_patterns + launchd,
        sealed_socket_patterns=host.sealed_socket_patterns + launchd,
        operator_readonly=tuple(operator_readonly),
        operator_writable=tuple(operator_writable),
        app_data_open=tuple(d for d in operator_writable if d in host.app_data_dirs),
        operator_ancestor_guards=tuple(path_ancestor_guards(operator_readonly)),
    )


#: The planner each backend renders from.
_PLANNERS: Mapping[
    str, Callable[[SandboxRequest, PlanHost, RendererCapabilities], ConfinementPlan]
] = {
    BACKEND_NAMESPACE: _namespace_plan,
    BACKEND_SEATBELT: _seatbelt_plan,
}


def user_runtime_root(uid: int) -> str:
    """The per-user runtime dir the launcher may stage bind sources on.

    One spelling for both readers: :func:`namespace_payload` lists it as a stand-in
    root, and the live adapter probes the SAME path for a per-user manager
    (``sandbox_session_services._runtime_dir_is_durable``), so the two can never name different
    directories.
    """
    return f"/run/user/{uid}"


def namespace_payload(plan: ConfinementPlan) -> dict[str, Any]:
    """The data the namespace launcher program reads, as JSON-safe values.

    This is the ONE substitution the launcher renderer makes. It is embedded in the
    program as a Python literal, so it carries no ``true``/``false``/``null``: every flag
    is an ``int``. Each value is spelled as the launcher has always received it, so a
    path appears in the program exactly as ``json.dumps`` writes it.
    """
    ids = plan.identities
    payload: dict[str, Any] = {
        "real_uid": plan.uid,
        "real_gid": plan.gid,
        "sensitive_dirs": list(plan.sensitive_dirs),
        "seal_windowless_masks": list(plan.seal_windowless_masks),
        "seal_windowed_masks": list(plan.seal_windowed_masks),
        "sensitive_dir_ids": {path: list(pair) for path, pair in ids.hidden_dir_ids.items()},
        "private_dirs": list(plan.windows),
        "private_dir_ids": {path: list(pair) for path, pair in ids.private_dir_ids.items()},
        "readonly_dirs": list(plan.readonly),
        "parent_pins": list(plan.runtime_ancestor_guards),
        "mask_parent_pins": list(plan.mask_parent_pins),
        "writable_dirs": list(plan.writable),
        "sensitive_files": list(plan.sensitive_files),
        "fail_closed_file_masks": [list(entry) for entry in ids.fail_closed_file_masks],
        "alias_credential_ids": [list(pair) for pair in ids.alias_credential_ids],
        "exec_cwd": plan.exec_cwd,
        "required_mask_targets": list(ids.required_mask_targets),
        # The link flag is an INT, not a bool: this data is embedded in the launcher as
        # PYTHON SOURCE, and ``json.dumps`` spells a bool ``true``/``false``, which
        # Python does not define -- the child would die with ``NameError`` before it
        # mounts anything, on every spawn. The fourth element (the KIND the name reached)
        # and the fifth and sixth (the referent's device and inode) travel as recorded;
        # an identity recorded without them is emitted at three, read as no kind.
        "mask_occupants": {
            name: [ident[0], ident[1], int(bool(ident[2]))] + [int(k) for k in ident[3:6]]
            for name, ident in ids.mask_occupants.items()
        },
        "crew_home_aliases": [list(entry) for entry in ids.crew_home_aliases],
        "published_file_record": (
            {
                "record": ids.published_file_record[0],
                "nonce": ids.published_file_record[1],
                "names": list(ids.published_file_record[2]),
            }
            if ids.published_file_record
            else {}
        ),
        "expose_files": [list(pair) for pair in plan.expose],
        "env_prefixes": list(plan.env_scrub_prefixes),
        "ssh_dir": plan.ssh_dir,
        "ssh_known_hosts": plan.ssh_known_hosts,
        "hide_ssh": int(plan.hide_ssh),
        "sandbox_level": plan.tier,
        "unreadable_masks": list(plan.unreadable_mask_leaves),
        "strict_host_key_opt": (
            " -o StrictHostKeyChecking=accept-new" if plan.ssh_accept_new else ""
        ),
        # Both roots are cross-fs tmpfs, which is what keeps a bind source from
        # corrupting its target's host directory entry on namespace teardown (see
        # ``pick_stand_in_root``). They differ in DURABILITY: ``/run/user/$UID`` is the
        # login session's runtime dir, which only a per-user systemd manager keeps
        # coherent -- without one, logind tears it down and remakes it across session
        # churn, and a bind source pinned inside it when that happens leaves the host
        # leaf (``.env``, a credential home, ``live_target.json``) a bind of a
        # now-empty inode, i.e. truncated. ``/dev/shm`` is a host-wide tmpfs no user
        # manager owns, so it survives that churn. So the volatile root leads only when
        # a manager is keeping it coherent; otherwise the durable one does. The
        # launcher still verifies cross-fs and still moves to the next candidate if the
        # chosen root is torn out mid-create -- this only decides which it reaches for
        # first. ``/run/user/$UID`` stays in the list either way: where it IS coherent
        # it is the better pick (login-scoped, auto-reclaimed at logout).
        "stand_in_roots": (
            [user_runtime_root(plan.uid), "/dev/shm"]
            if plan.runtime_dir_durable
            else ["/dev/shm", user_runtime_root(plan.uid)]
        ),
    }
    # Only when a spawn asked for one, so every other spawn renders the same launcher.
    if plan.readonly_windows:
        payload["readonly_windows"] = list(plan.readonly_windows)
    # Only under a data home other than the default one, so the default home renders the
    # launcher it rendered before, byte for byte.
    if plan.config_file_display:
        payload["config_file_display"] = plan.config_file_display
    # Only when the operator configured the layer, so an unset key renders the launcher
    # it rendered before the layer existed, byte for byte.
    if plan.operator_readonly:
        payload["operator_readonly_dirs"] = list(plan.operator_readonly)
    if plan.operator_writable:
        payload["operator_writable_dirs"] = list(plan.operator_writable)
    if plan.app_data_open:
        payload["app_data_open"] = list(plan.app_data_open)
    # Only on a host with a session bus to hide, so a host without one renders the
    # launcher it rendered before, byte for byte.
    if plan.bus_sockets:
        payload["bus_sockets"] = list(plan.bus_sockets)
    if plan.session_services_kept:
        payload["keep_session_bus"] = 1
    # Absent when the directory is unusable: the launcher then sets no TMUX_TMPDIR.
    if plan.tmux_tmpdir:
        payload["tmux_tmpdir"] = plan.tmux_tmpdir
    return payload
