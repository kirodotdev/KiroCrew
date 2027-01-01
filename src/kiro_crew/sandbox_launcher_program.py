#!/usr/bin/env python3
"""Namespace sandbox launcher — spawned by Kiro Crew.

The program a sandboxed agent spawn runs first on Linux. ``kiro_crew.sandbox_launcher``
renders this module's own source with ONE substitution, the plan's data (``_PLAN``
below); ``kiro_crew.sandbox.namespace_argv`` writes it to
``<config_dir>/run/kirocrew_sandbox_<pid>_<rand>.py`` and the gateway runs it as
``python -I -S <file> <agent argv...>``. So it imports nothing but the standard library,
and every import sits at module level, ahead of the isolation it builds.

:func:`main` forks. The parent writes the child's identity uid/gid maps and waits; the
child enters the user and mount namespaces (:func:`enter_namespaces`), then
:func:`run_child` builds the sandbox through its stages -- among them
:func:`stage_private_windows`, :func:`pin_seal_parents`, :func:`seal_readonly`,
:func:`mask_sensitive`, :func:`apply_carveouts`, :func:`mask_sensitive_files`,
:func:`mask_ssh_keys`, :func:`scrub_env`, :func:`drop_privileges`,
:func:`install_seccomp` and :func:`refuse_hardlinked_credentials` -- and ends in
:func:`exec_agent`.
:func:`run_child` and :func:`place_masks` fix the order. The child keeps the real uid
and gid: no uid 0, no uid 65534.

Every stage takes the :class:`Launch` it works on: the plan's data, the libc it mounts
through, and what earlier stages recorded. Imported as ``kiro_crew.sandbox_launcher_program``
the module does nothing at import, so the stages can be driven in-process with a stand-in
libc.
"""

import sys

if __name__ == "__main__":
    # Harden against stdlib shadowing. As a script this runs as
    # ``python <config_dir>/run/kirocrew_sandbox_*.py``, so CPython prepends the
    # script's own directory to sys.path, and a stray sibling module left there by
    # another process -- struct.py, os.py -- would shadow the real stdlib and crash
    # the imports below (seen in the wild: "ImportError: cannot import name 'calcsize'
    # from '/tmp/struct.py'", which kills the agent subprocess on spawn). ``sys`` is a
    # builtin and cannot be shadowed, so it is imported first; the launcher dir and
    # any cwd "" entry are dropped before anything resolves from the filesystem.
    sys.path[:] = [p for p in sys.path if p not in ("", sys.path[0])]

# Everything is imported up front, ``platform`` and ``struct`` too although only the
# seccomp step uses them: a FIRST-TIME stdlib import reads module files off disk, and
# once the child has entered its user and mount namespaces that read can be denied by
# the host's LSM (Ubuntu 24.04 with apparmor_restrict_unprivileged_userns=1 denies the
# post-unshare read, so an ``import platform`` at seccomp-install time would die with
# ModuleNotFoundError and fail every sandboxed spawn). Everything this launcher needs is
# imported while it is still pre-isolation, so no post-isolation code touches the
# filesystem for stdlib.
import ctypes  # noqa: E402
import fnmatch  # noqa: E402
import os  # noqa: E402
import platform as _plat  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import struct as _struct  # noqa: E402
import tempfile  # noqa: E402

_CLONE_NEWUSER = 0x10000000
_CLONE_NEWNS = 0x00020000
_MS_RDONLY = 1
_MS_NOSUID = 2
_MS_NODEV = 4
_MS_NOEXEC = 8
_MS_REMOUNT = 32
_MS_BIND = 4096
_MS_REC = 16384
_MS_PRIVATE = 1 << 18
#: Where the launcher reads the mounts of its own namespace.
_MOUNTINFO = "/proc/self/mountinfo"
#: Where the launcher reads which mount one of its descriptors sits on (``mnt_id:``).
_FDINFO = "/proc/self/fdinfo/%d"
#: ``umount2`` flag: take the mount out of this namespace's tree now and let the kernel
#: release it when the last reference goes. Retires a private window's staging mount,
#: which is a second path to that window's real tree.
_MNT_DETACH = 2
_PR_SET_DUMPABLE = 4

_O_PATH = getattr(os, "O_PATH", 0)
_ELOOP = __import__("errno").ELOOP
_EACCES = __import__("errno").EACCES
_ENOENT = __import__("errno").ENOENT
_EROFS = __import__("errno").EROFS
_EINVAL = __import__("errno").EINVAL

#: ``S_IFMT`` and friends, spelled out rather than taken from ``stat`` so the identity
#: helpers below read nothing but their arguments.
_S_IFMT = 0o170000
_S_IFLNK = 0o120000
_S_IFDIR = 0o040000
_S_IFREG = 0o100000

#: What follows the pid-tagged prefix in the name of a stage directory, one a tmpfs of
#: this mount namespace is mounted on (:func:`stage_stand_ins_privately`, the unreadable
#: mask's stage). From the host such a directory is empty, and it is a mount point,
#: never a bind source, so the janitor
#: (``kiro_crew.sandbox_mount_sweep._cleanup_stale_sandbox_mount_sources``) can remove
#: one a dead launcher left without proving that no namespace binds it. ``-`` is outside
#: ``tempfile``'s name alphabet, so no stand-in's random suffix starts with this text.
_STAGE_MARK = "stage-"


class _SockFprog(ctypes.Structure):
    """``struct sock_fprog { unsigned short len; struct sock_filter *filter; }``.

    Defined here, not in :func:`install_seccomp`: from Python 3.14 the first ``Structure``
    with ``_fields_`` imports ``ctypes._layout``, and like the imports above that has to
    happen before the isolation.
    """

    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_char_p)]


#: The environment name that carries the number of a descriptor the spawner reads: the
#: child writes one byte to it when the launcher stops before the command runs.
LAUNCH_REFUSED_FD_ENV = "KIROCREW_LAUNCH_REFUSED_FD"

#: How many children ``main`` forks at most: a second one only after the host removed the
#: first one's private stand-in stage while its masks were being placed.
_LAUNCH_ATTEMPTS = 2

#: How many times a file the gateway saves is sealed at most: again only when the name's
#: file was replaced during the try.
_SEAL_ATTEMPTS = 3


class _StageRemoved(Exception):
    """A mount failed because the host removed the private stand-in stage mid-setup.

    The host can remove the stage's directory: logind empties ``/run/user/$UID`` at a
    user's last logout, where a stage is made only when no system temp directory holds it
    (:func:`_stage_parent`), and any same-uid process can remove one in a temp directory.
    Removing a directory that is a mount point in another namespace detaches that mount
    there too. The descriptor held
    on the stage still reaches it, so stand-ins are still created on it, but the kernel
    refuses a bind from a mount outside the caller's namespace with ``EINVAL``. Nothing
    placed so far outlives the child: every mask lives in its own mount namespace, so
    ``main`` builds the sandbox once more in a fresh child.
    """


def _load_libc():
    """The libc ALREADY loaded into this interpreter, with the calls this launcher makes.

    dlopen(NULL), never ``ctypes.util.find_library``: on Linux that EXECUTES helper
    processes to locate libc (ldconfig first, then a PATH-resolved gcc/cc/objdump/ld
    once ldconfig yields no match, i.e. on musl hosts). This runs BEFORE the fork and
    before either unshare, under an environment the SPAWNING CALLER supplies, so on such
    a host a caller-controlled ``gcc`` on PATH would be same-user code execution ahead
    of the confinement this launcher exists to establish. The spawned userns probe in
    ``_PROBE_SHIM_CODE`` resolves libc the same way, for the same reason.
    ``ctypes.util`` is deliberately left unimported so a reintroduction fails loudly
    instead of silently reopening the PATH lookup.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mount.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    libc.mount.restype = ctypes.c_int
    libc.unshare.argtypes = [ctypes.c_int]
    libc.unshare.restype = ctypes.c_int
    libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.umount2.restype = ctypes.c_int
    # A libc without prctl(2) reads as ``None`` here, which every stage checks before use.
    setattr(libc, "prctl", getattr(libc, "prctl", None))
    if libc.prctl:
        libc.prctl.argtypes = [
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        libc.prctl.restype = ctypes.c_int
    return libc


def _host_stage_parent_owners():
    """Each stage-parent candidate's uid before the user namespace changes its view."""
    owners = {}
    for candidate in _STAGE_PARENT_DIRS:
        try:
            owners[candidate] = os.stat(candidate).st_uid
        except OSError:
            pass
    return owners


class Launch:
    """One launch: the plan's data, the libc it mounts through, and what the stages record.

    *plan* is the mapping ``kiro_crew.sandbox_plan.namespace_payload`` produces. *libc*
    needs ``mount``, ``umount2``, ``unshare`` and ``prctl`` (``None`` when libc exposes
    no prctl). *environ* is the environment the agent inherits. *execvp*, when given,
    stands in for ``os.execvp``, the call that replaces this process with the agent.
    """

    def __init__(self, plan, libc, environ=None, execvp=None):
        self.libc = libc
        self.environ = os.environ if environ is None else environ
        self.execvp = execvp
        self.real_uid = plan["real_uid"]
        self.real_gid = plan["real_gid"]
        self.sensitive_dirs = plan["sensitive_dirs"]
        self.sensitive_dir_ids = plan["sensitive_dir_ids"]
        self.private_dirs = plan["private_dirs"]
        self.private_dir_ids = plan["private_dir_ids"]
        #: The private windows remounted read-only after their bind. Absent from the
        #: payload when no spawn asked for one, which seals none.
        self.readonly_windows = frozenset(plan.get("readonly_windows", ()))
        self.readonly_dirs = plan["readonly_dirs"]
        self.parent_pins = plan["parent_pins"]
        #: The ``apps/<app>`` folder of each credential-masking app, pinned after every mask.
        self.mask_parent_pins = plan["mask_parent_pins"]
        self.writable_dirs = plan["writable_dirs"]
        #: The operator's read-only directories and the write exceptions inside them
        #: (``agent.sandbox_readonly_paths`` / ``agent.sandbox_readonly_exceptions``).
        #: Absent from the payload when unset, which applies nothing.
        self.operator_readonly_dirs = plan.get("operator_readonly_dirs", [])
        self.operator_writable_dirs = plan.get("operator_writable_dirs", [])
        #: The ``data/`` folders among those exceptions that keep their nested mounts as
        #: they were. Absent from the payload when no app is sealed.
        self.app_data_open = plan.get("app_data_open", [])
        self.sensitive_files = plan["sensitive_files"]
        #: The document Kiro Crew creates for a masked policy file, by path. Absent from
        #: the payload when no policy file is masked.
        self.created_documents = plan.get("created_documents", {})
        #: Session-bus socket names to mask (:func:`mask_sensitive_files`). Absent from
        #: the payload on a host with none.
        self.bus_sockets = plan.get("bus_sockets", [])
        #: Whether this spawn keeps the caller's bus address (the gateway's pod CLI).
        self.keep_session_bus = bool(plan.get("keep_session_bus", 0))
        #: The tmux socket directory to hand the agent, or "" for none.
        self.tmux_tmpdir = plan.get("tmux_tmpdir", "")
        self.fail_closed_file_masks = plan["fail_closed_file_masks"]
        self.alias_credential_ids = plan["alias_credential_ids"]
        #: The directory to enter after the seals and before exec, or "" for none.
        self.exec_cwd = plan.get("exec_cwd", "")
        #: The name of the directory this launcher was started in, read before any
        #: mount, or "" when it has none. Entered again after the seals when the plan
        #: names no ``exec_cwd``.
        try:
            self.inherited_cwd = os.getcwd()
        except OSError:
            self.inherited_cwd = ""
        self.required_mask_targets = frozenset(plan["required_mask_targets"])
        #: The masked directories that must be SEALED read-only when they carry no
        #: writable window: the caller-supplied masks (``extra_hidden_dirs`` -- an app
        #: bundle's ``data/``, a cron naming another app's tree) where a lost write is
        #: real data loss. The host vendor credential dirs (``.aws``, ``.docker``,
        #: ``.config/gcloud`` ...) are deliberately NOT here: their CLIs write ephemeral
        #: state into the empty stand-in on every run, so sealing them would break the
        #: tool rather than protect data. Absent in an older payload -> seal nothing,
        #: which is exactly main's behaviour before this control.
        self.seal_windowless_masks = frozenset(plan.get("seal_windowless_masks", ()))
        #: The masked directories sealed read-only even when private windows are bound
        #: inside them: the scratch root, whose windows are the only places a sandboxed
        #: process may write under it. Each window is a mount of its own, so the remount
        #: of the stand-in leaves it read-write. Absent in an older payload -> no mask is
        #: sealed around its windows.
        self.seal_windowed_masks = frozenset(plan.get("seal_windowed_masks", ()))
        self.mask_occupants = plan["mask_occupants"]
        #: ``{"record", "nonce", "names"}``: where the gateway records the config files
        #: it published itself, the nonce of the gateway process that built this plan,
        #: and the names whose changed occupant the pin may look up there. Empty in an
        #: older payload, which vouches for nothing -- the pin's behaviour before this.
        self.published_file_record = plan.get("published_file_record") or {}
        self.crew_home_aliases = plan["crew_home_aliases"]
        self.expose_files = plan["expose_files"]
        self.env_prefixes = plan["env_prefixes"]
        self.ssh_dir = plan["ssh_dir"]
        self.ssh_known_hosts = plan["ssh_known_hosts"]
        self.hide_ssh = bool(plan["hide_ssh"])
        self.sandbox_level = plan["sandbox_level"]
        #: The ``config.json`` a refusal tells the operator to edit. The plan carries it
        #: only for a data home other than the default one.
        self.config_file_display = plan.get("config_file_display", "~/.kiro/crew/config.json")
        self.unreadable_masks = plan["unreadable_masks"]
        self.strict_host_key_opt = plan["strict_host_key_opt"]
        self.stand_in_roots = plan["stand_in_roots"]
        #: What ``_pin_mount_path`` saw holding each NAME it pinned, ``(dev, ino,
        #: is_link)``, keyed by the decoded name. Written by the pin, read by the
        #: post-mount name check, so a link planted at the name AFTER the pin is told
        #: apart from a link the pin itself saw and followed.
        self.pinned_occupants = {}
        #: The ``(dev, ino)`` of every stand-in THIS launcher has created, mapped to
        #: the ``(dev, ino)`` of the OBJECT it was bound over. A mask list can carry one
        #: object under two spellings -- a symlinked ``$HOME`` lists each crew hidden
        #: leaf under both -- and once the first spelling is masked the second reaches
        #: the stand-in the first was bound to. That is the mask doing its job, and this
        #: map is how the pin tells it from a swapped object: a stand-in found at a name
        #: is accepted only when the name's carried expectation IS the object it masks.
        #: Membership alone would not do, because the stand-in source can fall back to
        #: the system tempdir on the home filesystem, where a same-UID writer can rename
        #: an enumerable stand-in onto a protected name.
        self.own_stand_ins = {}
        #: Every NAME this launcher has confirmed reaches one of its own stand-ins,
        #: mapped to that stand-in's ``(dev, ino)``. Read by the pin when a name is
        #: ABSENT: a mask list carries a leaf together with a directory above it, and
        #: once the directory's stand-in is bound the leaf is gone from every later
        #: look at its name. That absence is the mask in place, not the object moved,
        #: and it is told apart by asking whether an ancestor of the name reaches a
        #: stand-in recorded here RIGHT NOW. Names, not identities: the second spelling
        #: of a masked directory holds no mount of its own, yet the leaves under it are
        #: covered all the same.
        self.masked_names = {}
        #: Every private window this launcher has BOUND. A leaf under a window resolves
        #: into the window's real tree, not into the ancestor's stand-in, so an absent
        #: leaf there is a moved object and the nested re-hide must refuse it.
        self.bound_windows = set()
        #: Each root sealed around its windows that a later mask contains, mapped to a
        #: descriptor on its sealed mount, so it can be mounted back on top of that mask.
        self.sealed_mounts = {}
        #: The seals' parents whose pins land inside the operator's read-only layer, which
        #: are pinned on top of it; ``None`` until :func:`pin_seal_parents` reads them.
        self.layer_pins = None
        #: ``(written, resolved)`` spellings of the mask paths and ``~/.ssh``, read before
        #: the first mask is mounted (:func:`_mask_spelling`).
        self.mask_spellings = {}
        #: The tmpfs every bind source is created on, or ``None`` for the system tempdir.
        self.tmpfs_src = None
        #: ``(root_fd, stage, host_root)`` while the stand-ins are created on a tmpfs
        #: of this namespace's own (:func:`stage_stand_ins_privately`), else ``None``.
        self.stand_in_stage = None
        #: Each stage-parent candidate's uid in the host user namespace, read before the
        #: launcher creates its user namespace (:func:`_stage_parent`).
        self.stage_parent_owners = _host_stage_parent_owners()
        #: The system temp directory every stage directory is made in, or ``None`` to make
        #: them under the stand-in root (:func:`_stage_parent`).
        self.stage_parent = None
        #: The pid-tagged prefix of every bind source this launcher creates.
        self.src_prefix = ""
        #: The exposed files' bytes, read before the masks hide their parents.
        self.expose_data = {}
        #: Private window -> the staging mount that holds its real inode.
        self.private_stage = {}
        #: Private window -> ``(dev, ino)`` of the directory staged for it, which the
        #: window reads as once it is bound (:func:`confirm_sealed_roots`).
        self.staged_window_ids = {}
        #: Sealed root -> ``(host path of its stand-in, how)``: ``"open"`` until
        #: :func:`_close_stand_in_source` makes it ``"closed"`` (:func:`confirm_sealed_roots`).
        self.stand_in_sources = {}
        #: Whether this process made itself non-dumpable before unsharing its mounts.
        self.nondumpable = False
        #: Whether ``/`` could be looked up just before that (:func:`_denied_by_nondumpable`).
        self.root_lookup_worked = False
        #: ``(name, (dev, ino))`` of each root-owned file the system ssh config includes,
        #: read on the host before the fork (:func:`find_system_ssh_includes`).
        self.system_ssh_includes = []


# -- the launcher program continues in sandbox_launcher_parts/pinned_mounts.py --


def _root_lookup_error():
    """What looking up ``/`` fails with, or ``None``. ``stat`` needs no permission on it."""
    try:
        os.stat("/")
    except OSError as exc:
        return exc
    return None


def _denied_by_nondumpable(launch):
    """Whether turning non-dumpable is what got this process's path lookups denied.

    A seccomp user-notify supervisor outside Kiro Crew (an agent sandbox or an endpoint
    tool the gateway was started under) reads each path argument from the caller's
    memory. Once this process is non-dumpable it cannot, and it denies every such call.
    ``/`` could be looked up before and cannot be now, so no mode bit, host policy or
    plain seccomp filter is the cause: those answer the same both times. Asked only after
    a mask pin was denied, to explain that refusal and never to add one.
    """
    if not (launch.nondumpable and launch.root_lookup_worked):
        return False
    return isinstance(_root_lookup_error(), PermissionError)


def enter_namespaces(launch, c2p_w, p2c_r):
    """Unshare the user namespace, wait for the parent's maps, then the mount namespace.

    Signals the parent on *c2p_w* once the user namespace exists, waits on *p2c_r* for
    the uid/gid maps, and makes mount propagation private on ``/`` so no mask placed in
    this namespace can escape it.
    """
    libc = launch.libc
    if libc.unshare(_CLONE_NEWUSER) != 0:
        sys.exit(f"sandbox: unshare(NEWUSER) failed: errno {ctypes.get_errno()}")
    os.write(c2p_w, b"x")  # tell the parent
    os.close(c2p_w)
    maps_written = os.read(p2c_r, 1)  # wait for the maps
    os.close(p2c_r)
    if not maps_written:
        sys.exit(1)  # the parent stopped before the maps and has printed why

    # Non-dumpable BEFORE the mount namespace exists, not just around the unreadable
    # mask's stage: a same-uid process that opened /proc/<pid>/root after
    # unshare(CLONE_NEWNS) would keep a descriptor into this namespace's tree, reach the
    # stage tmpfs through it later and chmod the mode-0 stand-in readable. Opened before
    # the unshare, the same descriptor names the host tree, which never sees these
    # mounts. Restored once the sensitive-file masks are in place and the stage is
    # detached; exec resets it for the payload in any case. The parent has already
    # written the uid/gid maps, which is the one thing that needed this process to be
    # dumpable.
    launch.root_lookup_worked = _root_lookup_error() is None
    launch.nondumpable = bool(libc.prctl) and (libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) == 0)

    if libc.unshare(_CLONE_NEWNS) != 0:
        sys.exit(f"sandbox: unshare(NEWNS) failed: errno {ctypes.get_errno()}")

    _mount_or_die(
        launch, None, b"/", _MS_REC | _MS_PRIVATE, "making mount propagation private on /"
    )


def _home_device(environ):
    """The device of ``$HOME`` as *environ* spells it, or ``None`` when it cannot be read."""
    try:
        return os.stat(environ.get("HOME") or os.path.expanduser("~")).st_dev
    except OSError:
        return None


def pick_stand_in_root(launch):
    """Choose the tmpfs every bind source is created on, and tag sources with this pid.

    Same-fs binds (e.g. /tmp on ext4 over ~/.kiro/crew/.env on ext4) can corrupt the
    target's host directory entry via a kernel propagation race when the private
    namespace is torn down -- leaving the host file pointing at the empty source inode
    permanently. Cross-fs binds use distinct inode spaces and cannot leak that way. So
    each candidate (``/run/user/$UID``, then ``/dev/shm``) is verified to sit on a
    different filesystem from HOME; with none available the system default tempdir is
    used, pinned outside every tree this launcher masks or seals and every operator
    read-only directory, else inside a window it binds back, else, when the operator's
    read-only layer is set, where ``tempfile`` then picks among the values outside the
    trees and the platform defaults, inside that layer included
    (:func:`_pin_tempdir_outside_masks`), and the kernel-race risk accepted
    when the private stage is refused too -- better to function than to refuse to start.

    Every bind-mount SOURCE is tagged with this process's pid. The kernel pins a bind
    source for the mount's lifetime, so these entries cannot be unlinked here and are
    orphaned when the sandboxed process exits; the pid in the name is the liveness key
    the periodic janitor (``_cleanup_stale_sandbox_mount_sources``) probes to reclaim
    them. exec preserves the pid, so this pid IS the running agent's pid. The probe uses
    the sibling ``kirocrew_sbprobe_`` prefix, OUTSIDE the pid-parsed family, so the
    janitor never races its mkdtemp/rmdir window.
    """
    root = _first_stand_in_root(launch)
    if root is not None:
        launch.tmpfs_src = root
    else:
        _pin_tempdir_outside_masks(launch)
    launch.stage_parent = _stage_parent(launch)
    launch.src_prefix = "kirocrew_sb_%d_" % os.getpid()


#: The variables ``tempfile`` reads its default directory from, in its own order.
_TEMP_ENV_KEYS = ("TMPDIR", "TEMP", "TMP")

#: The directories ``tempfile`` tries after those variables on Linux, in its own order. The
#: working directory it tries last is not among them.
_TEMP_PLATFORM_DIRS = (
    "/".join(("", "tmp")),
    "/".join(("", "var", "tmp")),
    "/".join(("", "usr", "tmp")),
)

#: Where :func:`_stage_parent` looks for a stage's parent, in order. The janitor sweeps
#: the same directories for a dead launcher's stage.
_STAGE_PARENT_DIRS = _TEMP_PLATFORM_DIRS


def _temp_dir_holder(launch):
    """A judge of where a temporary directory sits: in a tree, a window, the layer or outside.

    The trees are every masked directory, every sealed path and, on the strict tier,
    ``~/.ssh``; the windows are those :func:`stage_private_windows` will bind; the layer is
    the operator's read-only directories. :func:`_pin_tempdir_outside_masks` and
    :func:`_stage_parent` both judge by it, before any mask is placed.
    """
    hidden = [os.path.normpath(t) for t in (*launch.sensitive_dirs, *launch.readonly_dirs)]
    if launch.hide_ssh:
        hidden.append(os.path.normpath(launch.ssh_dir))
    # The operator's read-only directories, write exceptions included: the layer's
    # recursive bind copies every mount below an entry, an exception's too.
    layer = [os.path.normpath(o) for o in launch.operator_readonly_dirs]
    # The windows :func:`stage_private_windows` will bind: each under a mask, and pinned
    # the way that stage pins it, so a link it would skip is no window here either.
    windows = []
    for p in launch.private_dirs:
        root = max(
            (d.rstrip("/") for d in launch.sensitive_dirs if p.startswith(d.rstrip("/") + "/")),
            key=len,
            default="",
        )
        if not root:
            continue
        try:
            os.close(_pin_below_mask(root, p))
        except (OSError, ValueError):
            continue
        windows.append(os.path.normpath(p))

    # Where ``tempfile`` resolves a relative variable: this process's working directory,
    # which nothing changes before :func:`enter_exec_cwd`.
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = None

    def _held_by(path):
        """``"tree"``, ``"window"``, ``"layer"`` or ``"outside"``, by :func:`_held_in`'s rule.

        A masked or sealed tree and a window are judged first, so an operator entry inside
        one never changes its answer.
        """
        groups = (("window", windows), ("tree", hidden))
        crew = _held_in(launch, path, groups, ("tree", "window"), cwd)
        return crew or _held_in(launch, path, (("layer", layer),), ("layer",), cwd) or "outside"

    return _held_by


def _pin_tempdir_outside_masks(launch):
    """Fix the system tempdir this launcher falls back to outside every tree it hides or seals.

    With no stand-in root, the private stand-in stage (:func:`stage_stand_ins_privately`) is
    made in ``tempfile``'s default directory, and so is every stand-in when that stage is
    refused. ``tempfile`` takes the directory from ``TMPDIR``, ``TEMP`` or ``TMP`` and
    caches it, and a spawn's environment names its scratch directory there, which sits
    under the masked scratch root. A stage made inside a tree this launcher then hides or
    seals is covered by that tree's own mount, so :func:`retire_stand_in_stage` cannot
    remove it and it stays in the host's tree. A stand-in made there is hidden or made
    read-only the same way, so the next create there, or the window bind that names it,
    ends the launch. The trees are every masked directory, every sealed path and, on the
    strict tier, ``~/.ssh``, which :func:`mask_ssh_keys` hides last. Each value is judged
    by :func:`_held_in`'s rule, a relative one from this launcher's working directory,
    which is where ``tempfile`` resolves it: under either its written or its resolved
    spelling inside a tree, it counts as inside, because the kernel follows a link such
    as a symlinked data home into the tree while the stage is still removed by the
    written name. This runs before any mask is placed, so it resolves through the host's
    tree.

    The first pass sets aside every variable that names a path inside a tree, clears the
    cache, lets ``tempfile`` pick and cache its directory from what is left (``/tmp`` and
    the platform's other defaults), and puts the values back for the agent; ``scrub_env``
    decides later what the agent keeps. A spawn's own scratch directory is a window the
    launcher binds back read-write inside the masked root, so it can hold the stage: the
    stage's host directory is still reached through the window bind when it is retired,
    and the stand-ins live on the stage's tmpfs. It cannot hold the stand-ins themselves
    when the stage is refused: the window's staging directory is then made inside the
    window, the root's mask covers it, and the bind that opens the window does not find
    it. So a variable naming a window :func:`stage_private_windows` will bind is tried
    only in a second pass, when nothing outside the trees is usable, and a stage refused
    after that ends the launch at the window bind. A directory ``tempfile`` falls back to
    that no variable and no platform default named, the working directory (the user's
    project), is never taken. With nothing left this refuses: a stage or stand-in created
    inside a tree would stay behind or end the launch later, less clearly.

    An operator read-only directory (``agent.sandbox_readonly_paths``) is avoided too, but
    never refused. :func:`seal_operator_readonly` binds it recursively after the stage is
    mounted, which copies the stage and the window stages on it read-only, inside a write
    exception as well, and that copy stays at the stage's host path once the stage is
    detached: a read-only view of every window's real tree, a leaf masked inside a window
    included. So a value inside one is set aside with the trees in both passes above.

    Each pass judges ``tempfile``'s one pick and tries nothing after it: ``tempfile`` stops
    at the first writable directory among the variables left in place and then ``/tmp``,
    ``/var/tmp`` and ``/usr/tmp``. So when no variable left in place is usable, a writable
    ``/tmp`` inside an operator entry ends both passes even where ``/var/tmp``, outside
    it, would be usable. When no earlier pass accepted its pick and the layer is set, a
    last pass leaves every value outside the trees in place and accepts ``tempfile``'s
    pick from them and the platform defaults when that pick lies outside the trees, in a
    window or inside the layer, so the spawn runs with its stage there; anything else
    still refuses as above.
    """
    _held_by = _temp_dir_holder(launch)
    layer = launch.operator_readonly_dirs

    # ``tempfile`` reads ``os.environ``; in a launch that IS the agent's environment.
    values = {k: os.environ[k] for k in _TEMP_ENV_KEYS if os.environ.get(k)}
    held = {k: _held_by(v) for k, v in values.items()}
    outside = [k for k in values if held[k] == "outside"]
    in_window = [k for k in values if held[k] == "window"]
    passes = [(outside, {"outside"})]
    if in_window:
        passes.append((outside + in_window, {"outside", "window"}))
    if layer:
        in_layer = [k for k in values if held[k] == "layer"]
        passes.append((outside + in_window + in_layer, {"outside", "window", "layer"}))
    for kept, accepted in passes:
        aside = {k: v for k, v in values.items() if k not in kept}
        for key in aside:
            del os.environ[key]
        tempfile.tempdir = None
        try:
            chosen = tempfile.gettempdir()
        except FileNotFoundError:
            chosen = None
        finally:
            os.environ.update(aside)
        named = {os.path.abspath(values[k]) for k in kept} | set(_TEMP_PLATFORM_DIRS)
        # ``tempfile`` returns a relative variable as given (``TMPDIR=.`` gives ``.``).
        chosen = os.path.abspath(chosen) if chosen is not None else None
        if chosen is not None and chosen in named and _held_by(chosen) in accepted:
            return
    sys.exit(
        "sandbox: BLOCKED -- no stand-in root qualified and no temporary directory "
        "outside the masked and sealed trees is usable, so the masks could not be "
        "placed. Make /run/user/<uid> or /dev/shm a writable tmpfs on another "
        "filesystem than HOME, or make /tmp writable, or lower agent.sandbox to run "
        "without this control deliberately."
    )


def _first_stand_in_root(launch, skip=None):
    """The first of ``launch.stand_in_roots`` other than *skip* that passes both checks.

    A root qualifies when it sits on a different filesystem from HOME and a probe
    directory can be created and removed in it. ``None`` when no candidate qualifies.
    """
    home_dev = _home_device(launch.environ)
    for candidate in launch.stand_in_roots:
        if candidate == skip:
            continue
        try:
            if home_dev is not None and os.stat(candidate).st_dev == home_dev:
                continue  # same fs as HOME -- no isolation, the race is still possible
            probe = tempfile.mkdtemp(dir=candidate, prefix="kirocrew_sbprobe_")
            try:
                os.rmdir(probe)
            except FileNotFoundError:
                pass  # an external cleaner won the race -- the root still works
            return candidate
        except (OSError, ValueError):
            continue
    return None


def _stage_warning(parent, why):
    sys.stderr.write(
        "sandbox: WARNING -- could not stage the stand-ins on a private tmpfs (%s); "
        "they stay in %s, where the host can delete them while this sandbox runs.\n" % (why, parent)
    )


def _covers_device(fd, under_dev):
    """Whether *fd* sits on a device other than *under_dev*: a fresh mount over it."""
    return os.fstat(fd).st_dev != under_dev


def stage_stand_ins_privately(launch):
    """Move the stand-in root onto a tmpfs that exists in this mount namespace only.

    The roots :func:`pick_stand_in_root` picks are shared with the host, and the host
    empties them while a sandbox runs: at a user's last logout systemd-logind removes
    ``/run/user/$UID`` and, with ``RemoveIPC=yes`` (its default), deletes every
    ``/dev/shm`` entry the uid owns, directories included. A deleted stand-in takes the
    private-window mount points inside it along, because removing a directory that is a
    mount point in another namespace detaches that mount there. The agent then loses
    its scratch window, ``$TMPDIR`` with it, and every create under it fails ENOENT.

    So one stage directory is made in a system temp directory, which neither empties
    (:func:`_stage_parent`), else under the chosen root, a tmpfs is mounted on it in
    this namespace, and every stand-in is created inside it through a descriptor held
    on the tmpfs root (``/proc/self/fd/<n>``), which no host-side rename or delete
    re-aims. The host sees one empty directory, which :func:`retire_stand_in_stage`
    removes once the masks are placed. A tmpfs is a filesystem of its own, so every bind
    source stays off HOME's filesystem, also when no candidate root qualified. The
    stage takes the stand-ins' pid-tagged prefix followed by ``_STAGE_MARK``
    (:func:`_stage_mkdtemp`), so the janitor reclaims one a killed launcher leaves on
    any host, also one whose ``/proc`` hides other users' tasks. Any failure keeps the
    host root, which is where the stand-ins lived before this stage existed.
    """
    try:
        stage = _stage_mkdtemp(launch)
    except OSError as exc:
        _stage_warning(launch.tmpfs_src or tempfile.gettempdir(), exc.strerror)
        return
    # Where the stand-ins stay when this stage fails, named in the warning. Read after
    # the create: a create under the stand-in root may have moved it to another root.
    parent = launch.tmpfs_src or tempfile.gettempdir()
    err = 0
    try:
        pin = os.open(stage, _O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError as exc:
        _stage_warning(parent, exc.strerror)
        return
    if not _stage_dir_is_ours(launch, pin):
        os.close(pin)
        _stage_warning(parent, "the stage was replaced")
        return
    try:
        # The device the stage sits on before the mount, read off the pin: the host
        # root itself can vanish before the comparison, and its name is not re-read.
        under_dev = os.fstat(pin).st_dev
        target = ("/proc/self/fd/%d" % pin).encode()
        if launch.libc.mount(b"tmpfs", target, b"tmpfs", _MS_NOSUID | _MS_NODEV, b"mode=0700") != 0:
            err = ctypes.get_errno() or -1
    finally:
        os.close(pin)
    root_fd = -1
    if not err:
        try:
            root_fd = os.open(stage, _O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
        except OSError:
            pass
        if root_fd >= 0 and not _covers_device(root_fd, under_dev):
            os.close(root_fd)
            root_fd = -1
    if root_fd < 0:
        try:
            os.rmdir(stage)
        except OSError:
            pass
        _stage_warning(parent, "errno %d" % err if err else "the stage was replaced")
        return
    launch.stand_in_stage = (root_fd, stage, launch.tmpfs_src)
    launch.tmpfs_src = "/proc/self/fd/%d" % root_fd


def retire_stand_in_stage(launch):
    """Detach the private stand-in stage and remove its empty host-side directory.

    Runs once every mask is placed; nothing after it creates a stand-in. Each mask
    bound from the stage holds the tmpfs by itself, so detaching the stage changes
    nothing the agent sees. It removes the second, writable path to every stand-in and
    frees the host's empty stage directory, except a stage reached through a read-only
    window, whose empty host directory stays. The descriptor names the stage's own mount, and
    no copy of it stays reachable at its host path once that is detached: the seals' parents
    outside the operator's read-only layer were pinned before the stage was mounted
    (:func:`run_child`), and the stage is made outside the layer's directories, or in a
    window, whose path the crew mask that holds the window covers, with any copy the layer
    or a seal parent pinned on top of it made there, since every crew mask is placed after
    both (:func:`_stage_parent`, :func:`_pin_tempdir_outside_masks`). Two stages leave a
    copy at that path: one the last pass of that function made inside the layer leaves the
    layer's read-only copy, and
    one made inside the folder of a credential-masking app leaves the copy that folder's pin
    makes after every mask (:func:`pin_mask_parents`), with the sealed stand-in's entry
    already covered in it.
    ``tmpfs_src`` goes back to the host root
    because the descriptor it named is closed here. A stage that will not detach stays
    mounted with a warning: the stand-ins are still out of the host's reach, and a sealed
    root's stand-in entry on it is already covered read-only (:func:`_close_stand_in_source`),
    which :func:`confirm_sealed_roots` checks.
    """
    if launch.stand_in_stage is None:
        return
    root_fd, stage, host_root = launch.stand_in_stage
    launch.stand_in_stage = None
    launch.tmpfs_src = host_root
    detached = launch.libc.umount2(("/proc/self/fd/%d" % root_fd).encode(), _MNT_DETACH) == 0
    err = 0 if detached else ctypes.get_errno()
    os.close(root_fd)
    if not detached:
        sys.stderr.write(
            "sandbox: WARNING -- could not detach the private stand-in stage %s (errno %d)"
            "; it stays mounted.\n" % (stage, err)
        )
        return
    try:
        os.rmdir(stage)
    except OSError:
        pass


#: What a create under the chosen stand-in root fails with once a different directory
#: stands at that name than the one the probe saw. systemd-logind removes
#: ``/run/user/$UID`` at a user's last logout and makes it again, ``root:root`` mode
#: 0700, at the next login; removing a mount point takes the mount out of this private
#: namespace as well, so the name then reads as that bare directory (EACCES), as
#: nothing (ENOENT), or as a read-only directory (EROFS).
_STAND_IN_ROOT_GONE = frozenset({_EACCES, _ENOENT, _EROFS})


def _on_stand_in_root(launch, create):
    """``create(root)`` under the stand-in root, moved to another root once if that one is gone.

    When the chosen root refuses the create with an errno in ``_STAND_IN_ROOT_GONE``, the
    remaining candidates are probed with the same checks :func:`pick_stand_in_root`
    applies, the first that qualifies becomes the stand-in root for this and every later
    create, and *create* runs once more there. With no qualifying candidate the original
    error propagates; when the second create fails too, that second error propagates.
    Either way the launch ends as it would have without the retry. Only where the
    stand-in lives changes: every mask is still placed, in the same order, over a
    stand-in this launcher created.
    """
    try:
        return create(launch.tmpfs_src)
    except OSError as exc:
        failed = launch.tmpfs_src
        if failed is None or exc.errno not in _STAND_IN_ROOT_GONE:
            raise
        replacement = _first_stand_in_root(launch, skip=failed)
        if replacement is None:
            raise
        sys.stderr.write(
            "sandbox: WARNING -- the stand-in root %s refused a create (errno %s); "
            "using %s instead.\n" % (failed, exc.errno, replacement)
        )
        launch.tmpfs_src = replacement
    return create(launch.tmpfs_src)


def _stand_in_mkdtemp(launch):
    """A fresh, empty stand-in directory under the stand-in root, by its path."""
    return _on_stand_in_root(
        launch, lambda root: tempfile.mkdtemp(dir=root, prefix=launch.src_prefix)
    )


def _stage_parent(launch):
    """The first of ``_STAGE_PARENT_DIRS`` that holds a stage safely, or ``None``.

    A stage directory is a mount point for a tmpfs of this namespace, so it needs no
    filesystem of its own the way a stand-in does, only a parent the host does not empty
    while the masks are placed. The stand-in roots are emptied: systemd-logind removes
    ``/run/user/$UID`` at a user's last logout and, with ``RemoveIPC=yes``, deletes the
    uid's ``/dev/shm`` entries, and removing the stage directory detaches its tmpfs from
    this namespace, which ends the attempt (:class:`_StageRemoved`). Neither touches the
    system temp directories. Their ``TMPDIR`` spelling is not used: a spawn names its
    scratch directory there, and the janitor sweeps these fixed paths for a dead
    launcher's stage.

    A parent qualifies when :func:`_temp_dir_holder` judges it outside every masked and
    sealed tree, window and operator read-only directory, since a recursive bind of any
    of those placed over a stage would copy it, and only an entry's owner can remove or
    rename it there. A parent that then refuses the create sends the stage to the stand-in
    root (:func:`_stage_mkdtemp`).
    """
    held_by = _temp_dir_holder(launch)
    for candidate in _STAGE_PARENT_DIRS:
        if held_by(candidate) != "outside":
            continue
        try:
            st = os.stat(candidate)
            host_owner = launch.stage_parent_owners.get(candidate)
            if host_owner is not None and _shared_dir_keeps_entries(
                st, host_owner, launch.real_uid
            ):
                return candidate
        except OSError:
            continue
    return None


def _shared_dir_keeps_entries(st, host_owner, real_uid):
    """Whether only this launch or root can remove an entry from the directory *st*.

    A temp directory other users write in must be sticky (``/tmp`` is mode ``1777``),
    and its host owner must be root or this launcher's account: a sticky directory's
    owner may remove every entry. One no other user can write in needs no sticky bit.
    """
    shared = st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    protected_shared = bool(st.st_mode & stat.S_ISVTX) and host_owner in (0, real_uid)
    return stat.S_ISDIR(st.st_mode) and (not shared or protected_shared)


def _stage_dir_is_ours(launch, fd):
    """Whether the directory *fd* holds is one this launcher made: its own, and closed to others.

    ``mkdtemp`` creates a fresh directory under a random name, mode ``0700``, and fails
    rather than reuse one that exists, and a sticky parent keeps other users from swapping
    it. This holds that on the descriptor the stage is mounted through, so a directory or
    link put at the name between the create and the open is never mounted on.
    """
    st = os.fstat(fd)
    return stat.S_ISDIR(st.st_mode) and st.st_uid == launch.real_uid and not st.st_mode & 0o077


def _stage_mkdtemp(launch):
    """A fresh, empty stage directory, by its path.

    Made in :func:`_stage_parent`'s pick while no private stand-in stage is mounted,
    else under the stand-in root: once one is, that root is the stage's own tmpfs, which
    no host process reaches (the unreadable mask's stage). Named like a stand-in with
    ``_STAGE_MARK`` after the pid-tagged prefix. Only a directory that is
    a mount point for a tmpfs of this namespace and never a bind source may be made
    here: the janitor removes a dead launcher's empty stage without the coverage proof
    that keeps a live mount's source in place.
    """
    if launch.stage_parent is not None and launch.stand_in_stage is None:
        try:
            return tempfile.mkdtemp(dir=launch.stage_parent, prefix=launch.src_prefix + _STAGE_MARK)
        except OSError:
            pass
    return _on_stand_in_root(
        launch, lambda root: tempfile.mkdtemp(dir=root, prefix=launch.src_prefix + _STAGE_MARK)
    )


def _stand_in_mkstemp(launch):
    """``(fd, path)`` of a fresh, empty stand-in file under the stand-in root."""
    return _on_stand_in_root(
        launch, lambda root: tempfile.mkstemp(dir=root, prefix=launch.src_prefix)
    )


# -- the launcher program continues in sandbox_launcher_parts/mask_stages.py --


# -- the launcher program continues in sandbox_launcher_parts/sealed_roots.py --


# -- the launcher program continues in sandbox_launcher_parts/exec_lockdown.py --


def place_masks(launch):
    """Place every mount, in the order the kernel's mount semantics require.

    Windows are staged before anything is masked, the operator's read-only layer lands
    next so every crew rule is placed on top of it, the seals' parents inside that layer
    are pinned on top of it, read-only seals land before the hides placed on top of them,
    carve-outs after the seals they punch through, the exposed files are restored into
    their empty masks, the single files and ``~/.ssh`` are masked, and the folder of each
    app that declares a credential mask is pinned last, over masks already in place. A
    root sealed around its windows is mounted back on top of every mask that contains it.
    Every other seal parent is pinned before this runs (:func:`run_child`).
    """
    stage_private_windows(launch)
    seal_operator_readonly(launch)
    pin_seal_parents(launch, True)
    seal_readonly(launch)
    mask_sensitive(launch)
    apply_carveouts(launch)
    restore_exposed_files(launch)
    verify_fail_closed_aliases(launch)
    mask_sensitive_files(launch)
    mask_ssh_keys(launch)
    pin_mask_parents(launch)
    # Every mask that could contain a sealed root is placed; its descriptor is not needed.
    while launch.sealed_mounts:
        os.close(launch.sealed_mounts.popitem()[1])


def run_child(launch, argv):
    """Build the sandbox in this (already namespaced) process, then exec *argv*.

    Every mask is placed before the environment is scrubbed and the process confined,
    every sealed root is confirmed sealed once the stand-in stage is retired, and the
    crew-home aliases are checked on both sides of the masks. The seals' parents are
    pinned before the stand-in stage is mounted: the pin is a recursive bind, which
    copies every mount already below it, and a copy of the stage would keep each
    stand-in reachable, writable, at its host path after the stage was detached by its
    descriptor. Those inside the operator's read-only layer are pinned on top of it
    (:func:`place_masks`). The system ssh config's root-owned includes get their read-only
    copies after every mask, so a mask over one of them is seen and the copy skipped, and
    before the stage is retired, which holds the copies (:func:`stand_in_system_ssh_includes`).
    When a test sets ``KIROCREW_SANDBOX_MOUNT_REPORT=1``, the mounts are
    reported once they are built or a stage refused (:func:`report_mount_view`).
    """
    pick_stand_in_root(launch)
    check_crew_home_aliases(launch)
    preread_exposed_files(launch)
    try:
        pin_seal_parents(launch)
        stage_stand_ins_privately(launch)
        place_masks(launch)
        stand_in_system_ssh_includes(launch)
        retire_stand_in_stage(launch)
        confirm_sealed_roots(launch)
        confirm_crew_home_aliases(launch)
    finally:
        report_mount_view(launch)
    scrub_env(launch)
    drop_privileges(launch)
    install_seccomp(launch)
    refuse_hardlinked_credentials(launch)
    enter_exec_cwd(launch)
    exec_agent(launch, argv)


def main(plan, libc=None, argv=None):
    """Fork; the parent maps the child's ids and waits, the child builds the sandbox and execs.

    *plan* is this launch's data, *libc* the C library to mount through (the process's
    own when omitted) and *argv* the agent command (``sys.argv[1:]`` when omitted). When
    the environment names a descriptor under :data:`LAUNCH_REFUSED_FD_ENV`, the name is
    taken out of it and the child writes one byte there if it stops before the exec. A
    child that lost its stand-in stage to the host (:class:`_StageRemoved`) is replaced by
    one fresh child; the last one allowed refuses instead.
    """
    launch = Launch(plan, _load_libc() if libc is None else libc)
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        sys.exit("sandbox_launcher: no command given")

    # Export this launcher's HOST pid before any fork/namespace work. The gateway
    # records exactly this pid (its direct Popen child) when it writes
    # ``session_pid_<pid>.txt`` on session claim, so in-sandbox identity resolvers can
    # look the file up directly via this env var instead of walking /proc -- which breaks
    # whenever the subtree's view of pids diverges from the host's.
    launch.environ["KIROCREW_HOST_PID"] = str(os.getpid())
    # Before the fork and the user namespace, while root still reads as uid 0.
    find_system_ssh_includes(launch)

    refused = launch.environ.pop(LAUNCH_REFUSED_FD_ENV, None)
    refused_fd = None if refused is None else int(refused)

    for attempt in range(1, _LAUNCH_ATTEMPTS + 1):
        last = attempt == _LAUNCH_ATTEMPTS
        # Two pipes for parent<->child synchronization, and before the last attempt a
        # third the child marks when the host removed its stand-in stage. Each is closed
        # by the exec, so the command never holds one.
        c2p_r, c2p_w = os.pipe()  # child signals "unshare done"
        p2c_r, p2c_w = os.pipe()  # parent signals "maps written"
        again_r, again_w = (-1, -1) if last else os.pipe()

        pid = os.fork()

        if pid > 0:
            # The spawner's descriptor stays open here until no further child can need it.
            if refused_fd is not None and last:
                os.close(refused_fd)
            if not last:
                os.close(again_w)
            # Parent: write the identity uid/gid map.
            os.close(c2p_w)
            os.close(p2c_r)
            # Empty when the child stopped before unshare(NEWUSER): it has printed why and
            # has no namespace of its own to map, so only its exit status is left to pass on.
            if os.read(c2p_r, 1):
                with open(f"/proc/{pid}/setgroups", "w") as f:
                    f.write("deny")
                with open(f"/proc/{pid}/uid_map", "w") as f:
                    f.write(f"{launch.real_uid} {launch.real_uid} 1\n")
                with open(f"/proc/{pid}/gid_map", "w") as f:
                    f.write(f"{launch.real_gid} {launch.real_gid} 1\n")
                os.write(p2c_w, b"x")  # signal the child to proceed
            os.close(c2p_r)
            os.close(p2c_w)
            _, status = os.waitpid(pid, 0)
            if not last:
                stage_removed = os.read(again_r, 1) == b"x"
                os.close(again_r)
                if stage_removed:
                    continue
            code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 1
            sys.exit(code)
        break
    # Child: unshare, wait for the maps, mount, exec.
    os.close(c2p_r)
    os.close(p2c_w)
    if not last:
        os.close(again_r)
    if refused_fd is not None:
        os.set_inheritable(refused_fd, False)  # the exec closes it
    try:
        try:
            enter_namespaces(launch, c2p_w, p2c_r)
            run_child(launch, argv)
        except _StageRemoved as removed:
            if last:
                sys.exit(
                    "sandbox: BLOCKED -- %s failed: the host removed the private stand-in "
                    "stage on each of %d attempts to build the sandbox, so the control "
                    "could not be established and the agent would run with the path "
                    "visible." % (removed, _LAUNCH_ATTEMPTS)
                )
            sys.stderr.write(
                "sandbox: WARNING -- %s failed: the host removed the private stand-in "
                "stage meanwhile; building the sandbox again.\n" % removed
            )
            sys.stderr.flush()
            os.write(again_w, b"x")
            # Not a refusal, so the spawner's descriptor gets no byte from this child.
            os._exit(1)
    except SystemExit:
        # Every stop before the exec is a sys.exit; a successful exec never returns.
        if refused_fd is not None:
            try:
                os.write(refused_fd, b"x")
            except OSError:
                pass
        raise


_PLAN = None  # the renderer substitutes the plan here

if __name__ == "__main__":
    main(_PLAN)
# -- the launcher program ends above this line --
# Imported as ``kiro_crew.sandbox_launcher_program``, this module binds every definition its
# parts hold and runs their functions on its own globals, so it stays the one namespace the
# rendered program is and a patch of a name here reaches every stage that reads it; see
# ``kiro_crew.sandbox_launcher_parts``. The renderer drops these lines.
from kiro_crew._facade_compose import compose as _facade_compose  # noqa: E402
from kiro_crew.sandbox_launcher_parts.exec_lockdown import (  # noqa: E402
    _drop_sealed_temp_env,
    _exec_cwd_base,
    _fold_crew_home_alias,
    _git_ssh_config_file,
    _git_ssh_identity_opts,
    _held_in,
    _lexical,
    _ssh_config_loadable,
    _ssh_config_words,
    drop_privileges,
    enter_exec_cwd,
    exec_agent,
    install_seccomp,
    refuse_hardlinked_credentials,
    scrub_env,
    seccomp_deny_table,
    seccomp_program,
)
from kiro_crew.sandbox_launcher_parts.mask_stages import (  # noqa: E402
    _close_stand_in_source,
    _created_document,
    _exposed_parents_below,
    _glob_leaf_matches,
    _held_below,
    _hold_seal_parent,
    _hold_sealed_mount,
    _make_sealed_mount_points,
    _mask_bus_sockets,
    _mask_order,
    _mask_spelling,
    _mount_id_of,
    _mount_ids_at,
    _mount_points_below,
    _mount_private_tmpfs,
    _name_reaches,
    _open_unreadable_stand_in,
    _pin_below_mask,
    _pin_over_themselves,
    _pinned_inside_layer,
    _reach_stand_in,
    _read_ssh_config_file,
    _reattach_sealed_masks,
    _record_sealed_source,
    _retire_unreadable_stage,
    _seal_masked_dir_if_windowless,
    _seal_once,
    _seal_path,
    _sealed_mounts_under,
    _ssh_include_matches,
    _ssh_include_warning,
    _stage_is_fresh_mount,
    _stand_in_system_ssh_include,
    _unescape_mount_point,
    apply_carveouts,
    check_crew_home_aliases,
    find_system_ssh_includes,
    mask_sensitive,
    mask_sensitive_files,
    mask_ssh_keys,
    pin_mask_parents,
    pin_seal_parents,
    preread_exposed_files,
    restore_exposed_files,
    seal_operator_readonly,
    seal_readonly,
    stage_private_windows,
    stand_in_system_ssh_includes,
    verify_fail_closed_aliases,
)
from kiro_crew.sandbox_launcher_parts.pinned_mounts import (  # noqa: E402
    _any_kind,
    _carried_occupant,
    _cover_stage,
    _covered_by_own_mask,
    _kind_reached,
    _locked_mount_flags,
    _mask_required,
    _mode_is_link,
    _mount_or_die,
    _mount_or_warn,
    _path_bytes,
    _path_text,
    _pin_mount_path,
    _pin_stand_in,
    _published_by_gateway,
    _read_published_record,
    _register_stand_in,
    _retire_stage_or_die,
    _stand_in_identity,
    _stand_in_stage_removed,
    _verify_masked_name,
)
from kiro_crew.sandbox_launcher_parts.sealed_roots import (  # noqa: E402
    _confirm_no_writable_source,
    confirm_crew_home_aliases,
    confirm_sealed_roots,
    report_mount_view,
)

#: The composed parts, in the order their text runs in the program.
_PARTS = (
    "kiro_crew.sandbox_launcher_parts.pinned_mounts",
    "kiro_crew.sandbox_launcher_parts.mask_stages",
    "kiro_crew.sandbox_launcher_parts.sealed_roots",
    "kiro_crew.sandbox_launcher_parts.exec_lockdown",
)
_facade_compose(globals(), [sys.modules[part] for part in _PARTS])
