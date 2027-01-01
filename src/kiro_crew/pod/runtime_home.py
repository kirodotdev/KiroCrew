"""A pod's isolated home: fixture seeding, its OS home, and reclamation.

Everything here writes into or deletes from a pod home, and does so through
pinned directory descriptors (``pinned_fs``) so a link or name substitution under
the pod root cannot redirect the operation. Windows has no ``dir_fd``; its twins
hold a ``pin_directory`` handle on each level instead and state the narrower
guarantee they give. Seed sanitization, the owner-only directory helper and the
platform flags stay in :mod:`kiro_crew.pod.runtime` and are read from there at
call time, the namespace the pod suite patches.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import secrets
import stat
import sys
import time
from pathlib import Path

from kiro_crew import gateway_lock, pinned_fs, platform_compat
from kiro_crew import seed as seed_mod
from kiro_crew import user_json
from kiro_crew.atomic_write import atomic_write_at
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.config import loosening_provenance
from kiro_crew.config.loosening_provenance import LEAF_CONFIG
from kiro_crew.identity_stores import store_mappings
from kiro_crew.platform_compat import is_link_or_junction, pin_directory
from kiro_crew.pod import home_liveness, launchd, runtime
from kiro_crew.pod import windows as win_backend
from kiro_crew.pod.config import PodConfig
from kiro_crew.pod.runtime import PodError
from kiro_crew.seed import SeedError
from kiro_crew.shell_quoting import shell_quoted

#: Times a pod-home ``mkdir``-then-``open`` pair is re-run when the directory THIS
#: call created is removed between the two syscalls. There is no atomic "create
#: this directory and open it", so a removal lands INSIDE the sequence and no
#: ordering of the two calls closes that window; the answer is to run the
#: sequence again, with no sleep, against the descriptor already pinned. The
#: re-attempt covers a directory the call created and no other: one it merely MET
#: held state a fresh empty directory would silently stand in for, so that case
#: is reported instead. Past this many losses the removals are not a race but
#: something removing the directory repeatedly, which no number of attempts fixes
#: and an operator has to see.
#:
#: :mod:`kiro_crew.pinned_fs` and :mod:`kiro_crew.platform_log_append` each hold a
#: private bound of the same name and the same value for their own
#: create-then-open pairs, and they stay separate deliberately: each governs a
#: different sequence with a different cost of losing, so sharing one constant
#: would mean tuning any one of them silently retunes the others.
_CREATE_ATTEMPTS = 3


def is_scenario_ref(value: str) -> bool:
    """Return whether a seed value is a fixture name rather than a directory path."""
    if not value or value.startswith(("~", ".")):
        return False
    if "/" in value or "\\" in value or os.sep in value:
        return False
    return True


def resolve_seed_scenario(value: str) -> str:
    """Validate that *value* names a shipped fixture."""
    available = seed_mod.available_fixtures()
    if value in available:
        return value
    listed = ", ".join(available) if available else "(none)"
    raise PodError(
        f"unknown seed scenario {value!r}. Available scenarios: {listed}.\n"
        f"  To seed from a directory instead, pass a path: "
        f"--seed ./{value} or --seed /abs/path/{value}"
    )


def _open_seed_regular_file(home_fd: int, name: str) -> int:
    """Open seed metadata without letting a FIFO block before type validation."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(name, flags, dir_fd=home_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"seeded home entry {name!r} is not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _floored_config_text(raw: bytes | None) -> str:
    """*raw* ``config.json`` bytes (``None``: no file) with the seed floor applied."""
    data: dict = {}
    if raw is not None:
        if len(raw) > 1024 * 1024:
            raise PodError("seeded config.json exceeds the 1 MiB pod setup limit")
        try:
            data = json.loads(user_json.strip_utf8_bom(raw.decode("utf-8", errors="strict")))
        except UnicodeError as exc:
            raise PodError(f"could not read seeded config.json: {exc}") from exc
        except ValueError as exc:
            raise PodError(f"seeded config.json is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise PodError("seeded config.json must contain a JSON object")
    runtime._apply_seed_config_floor(data)
    return json.dumps(data, indent=2)


def _prepare_seeded_home_fd(home_fd: int) -> None:
    """Finish pod-owned setup without reopening the seeded home by name.

    The file is floored and published on every run, for a gateway that reads it as
    written. Where enforcing, the POD's data home endorses the same bytes, or, when the
    file differs from the pod's endorsed copy (a raw edit, left pending), that copy floored.
    """
    enforcing = loosening_provenance.enforcement_active()
    endorsed = loosening_provenance.endorsed_copy_at(home_fd, LEAF_CONFIG) if enforcing else None
    disk: bytes | None = None
    try:
        fd = _open_seed_regular_file(home_fd, LEAF_CONFIG)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise PodError(f"could not open seeded config.json: {exc}") from exc
    else:
        try:
            disk = bounded_read_fd(fd, 1024 * 1024 + 1)
        except OSError as exc:
            raise PodError(f"could not read seeded config.json: {exc}") from exc
        finally:
            os.close(fd)
    out = _floored_config_text(disk)
    copy = out if endorsed is None or endorsed == disk else _floored_config_text(endorsed)
    with contextlib.ExitStack() as stack:
        if enforcing:
            stack.enter_context(loosening_provenance.endorsing_at(home_fd, LEAF_CONFIG, copy))
        atomic_write_at(home_fd, LEAF_CONFIG, out, fsync=True, mode=0o600)

    # Creating ``workspace`` and opening it are two syscalls, and a removal landing
    # between them is an interleaving no ordering closes; tolerating only the
    # ``FileExistsError`` half handles a concurrent writer and not a concurrent
    # remover. The pair is re-run, bounded, against the SAME held home
    # descriptor -- a retry resolves no name, so it cannot be steered -- but only
    # for a directory THIS call created: on the restart path a met ``workspace``
    # holds the pod's own state, and re-creating it empty would boot the pod over
    # the loss without a word. Errors carry no full path because this function
    # holds only a descriptor; both callers wrap ``OSError`` into a ``PodError``
    # that names the pod home.
    lost: FileNotFoundError | None = None
    for _ in range(_CREATE_ATTEMPTS):
        ours = True
        try:
            os.mkdir("workspace", 0o700, dir_fd=home_fd)
        except FileExistsError:
            ours = False
        except FileNotFoundError as exc:
            # The held HOME is gone, so there is nothing to create the workspace
            # in; every further attempt would land here too, so it is reported at
            # once, saying what happened rather than leaving a bare relative leaf.
            raise FileNotFoundError(
                errno.ENOENT,
                "the pod home was removed while its 'workspace' directory was "
                "being created in it",
                "workspace",
            ) from exc
        try:
            workspace_fd = os.open("workspace", pinned_fs.dir_flags(), dir_fd=home_fd)
        except FileNotFoundError as exc:
            if not ours:
                raise FileNotFoundError(
                    errno.ENOENT,
                    "the pod home's 'workspace' directory already existed when this "
                    "seed met it and was removed before it could be opened, so "
                    "whatever it held is gone; refusing to re-create it empty",
                    "workspace",
                ) from exc
            lost = exc
            continue
        os.close(workspace_fd)
        return
    raise FileNotFoundError(
        errno.ENOENT,
        "the pod home's 'workspace' directory was removed between its creation "
        f"and its open, {_CREATE_ATTEMPTS} attempts in a row",
        "workspace",
    ) from lost


def _fixture_name_from_manifest_text(text: str) -> str:
    """Read the one package-owned scalar used as the seed completion marker."""
    for line in text.splitlines():
        if not line.startswith("fixture-name:"):
            continue
        recorded = line.partition(":")[2].strip()
        if len(recorded) >= 2 and recorded[0] == recorded[-1] and recorded[0] in "\"'":
            recorded = recorded[1:-1]
        return recorded
    return ""


def _seeded_scenario_from_fd(home_fd: int) -> str | None:
    """Return the completion marker from a pinned pod-home descriptor."""
    fd = -1
    try:
        fd = _open_seed_regular_file(home_fd, seed_mod.FIXTURE_MANIFEST)
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
            fd = -1
            return _fixture_name_from_manifest_text(handle.read(64 * 1024))
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _refuse_reparse_chain(home_dir: Path) -> None:
    """Refuse when any component of *home_dir* or its parents is a reparse point.

    The win32 stand-in for the ``O_NOFOLLOW`` on every component of a pinned walk.
    Windows exposes no ``dir_fd``, so the ancestors cannot be held open one at a
    time; screening each of them for a symlink or a junction is what keeps a
    planted link from redirecting the whole pod home somewhere else. Checked from
    the drive root downward so the outermost swap is the first refusal.
    """
    for component in (*reversed(home_dir.parents), home_dir):
        if pinned_fs.is_reparse_point(component):
            raise PodError(
                f"refusing to seed pod home {home_dir}: {component} is a symbolic link "
                "or a junction, so the path does not name the directory it appears to"
            )


def _seed_home_windows(cfg: PodConfig, name: str, scenario: str, home_dir: Path) -> bool:
    """Populate pod *name* on win32, stating exactly what it does and does not prove.

    **The guarantee, and the ORDER is the guarantee.** The deepest ancestor of the
    home that already exists is screened for a reparse point and PINNED before
    anything is created, and every level below it is created under the pin of the
    level above; the home itself is then created by this process and a handle plus
    an :func:`pinned_fs.fd_real_path` witness is taken on it -- the kernel's own
    name for the inode now held open, which carries no link component left to
    swap. Both paths run under that pin, the fresh seed and the
    already-seeded restart. Each fixture file is copied from a pinned source
    descriptor (``copy_file_pinned``'s ``src_fd`` form, the only pinned source form
    on this platform) into an ``O_CREAT | O_EXCL`` destination under that witnessed
    home, so nothing existing is ever overwritten. The witness is re-read before the
    completion manifest is published, so a home that changed identity mid-seed is
    refused instead of booted, and the manifest stays the last write -- a partial
    tree carries no completion marker and is refused on the next ``up``.

    **The residual, named rather than implied.** The held handle is opened without
    ``FILE_SHARE_DELETE`` (``platform_compat.pin_directory``), so from the moment
    the anchor pin is taken the home and every directory above it can be neither
    renamed nor deleted; an ancestor swap after that point is refused by the
    kernel, not merely detected. Before it, the anchor is still LOCATED by name,
    and no witness closes that -- a witness taken before the pin can only be
    compared against itself. What also stays open is the home's CONTENTS: each
    fixture entry is reached by name under the pinned home, so a process running as
    this same user could plant a reparse point at a not-yet-written child name
    inside that window. ``O_EXCL`` refuses an entry that already exists, which
    covers a planted file or link at a leaf, and the ``_prepare_seeded_home_dir``
    screen covers the two subdirectories the seed creates. Windows offers no
    ``dir_fd`` to close the rest of that window, and a pod home lives under a plane
    root only this user can write, so the residual is exactly the trust domain the
    OS already grants that user -- the same boundary ``pod/README.md`` records for
    pod isolation generally.

    Returns True when this call seeded the home, False when a complete seed for the
    requested scenario is already present -- the same contract as the POSIX branch.
    """
    _refuse_reparse_chain(home_dir)
    fds: list[int] = []
    home_fd = -1
    try:
        try:
            # Pin BEFORE creating, for the reason
            # ``_pin_outermost_existing_windows`` documents: the old order walked
            # the ancestors with ``mkdir(parents=True)`` and took its first pin
            # only at the home itself, so an ancestor swapped in that window had
            # the whole fixture -- and the completion marker that certifies it --
            # published inside the swapped tree, and this function returned True.
            anchor_fd, anchor = _pin_outermost_existing_windows(home_dir, what="the pod home")
            fds.append(anchor_fd)
            target = anchor
            for part in home_dir.relative_to(anchor).parts[:-1]:
                target = target / part
                fds.append(_pin_created_dir_windows(fds[-1], target, what=f"pod root {part}"))
        except OSError as exc:
            raise PodError(f"could not prepare pod root {home_dir.parent}: {exc}") from exc

        # The LAST level is created here rather than through
        # ``_pin_created_dir_windows`` because this branch has to know whether IT
        # created the home: that helper's ``mkdir(exist_ok=True)`` would erase the
        # fresh / already-seeded distinction the restart path below depends on. The
        # screen it would have done is done here instead, and the parent is pinned
        # either way, so the ordering guarantee is unchanged.
        if pinned_fs.is_reparse_point(home_dir):
            raise PodError(
                f"refusing to seed pod home {home_dir}: it is a symbolic link or a "
                "junction, so the path does not name the directory it appears to"
            )
        fresh = True
        try:
            home_dir.mkdir(mode=0o700)
        except FileExistsError:
            fresh = False
        except OSError as exc:
            raise PodError(f"could not create pod home {home_dir}: {exc}") from exc

        # Pinned and witnessed for BOTH paths, including the restart path below.
        # Reading the completion marker and re-preparing the home purely by name
        # would let a pod that has been seeded once be restarted out of a directory
        # swapped in since, which is the one path where nothing at all is held.
        #
        # TRANSLATED in the same operation that takes the pin, exactly as the POSIX
        # branch translates its ``os.open(..., dir_flags())``: ``pin_directory``
        # refuses anything that is not a plain directory -- a stale FILE left at the
        # home name, or a reparse point planted between the screen above and this
        # open -- and it does so with ``NotADirectoryError``. ``boot`` and the
        # scenario call site catch only ``PodError``, so an untranslated one escapes
        # as an UNINSTRUMENTED crash: no FATAL line, no recorded refusal, no terminal
        # exit code. Do NOT pre-screen with ``home_dir.is_dir()`` instead -- that is a
        # by-name stat which FOLLOWS a reparse point, so it passes the adversarial
        # case this open exists to refuse, and it re-opens the check/use window the
        # pin closes.
        try:
            home_fd = pin_directory(home_dir)
        except OSError as exc:
            raise PodError(
                f"pod home {home_dir} is not a plain directory; refusing to seed it: {exc}"
            ) from exc
        witness = pinned_fs.fd_real_path(home_fd)
        if not witness:
            # Fail CLOSED: with no witness there is nothing to validate the writes
            # against, which is the one thing that makes a by-name destination
            # acceptable here at all.
            raise PodError(
                f"could not read the real path of pod home {home_dir} from its own "
                "handle, so a seed written by name cannot be validated; refusing"
            )

        # ONE translation frame over BOTH paths, like the POSIX branch's single
        # ``try`` around its restart and fresh-seed blocks: an OSError from the
        # restart path (``iterdir``, ``_prepare_seeded_home_dir``) is a refusal in
        # exactly the same sense as one from the copy, and only ``PodError`` survives
        # this frame.
        try:
            if not fresh:
                # Same fresh / already-populated split the POSIX branch makes: a home
                # that already carries THIS scenario's completion marker is restarted
                # unchanged, and anything else is refused rather than overwritten.
                if not home_dir.is_dir():
                    raise PodError(
                        f"pod home {home_dir} is not a plain directory; refusing to seed it"
                    )
                if any(home_dir.iterdir()):
                    recorded = _seeded_scenario_in_dir(home_dir)
                    if recorded != scenario:
                        found = f"scenario {recorded!r}" if recorded else "no completion marker"
                        raise PodError(
                            f"pod home {home_dir} is populated but holds {found}, not "
                            f"requested scenario {scenario!r}; refusing to boot or overwrite "
                            f"it. Run `kirocrew pod down {name}` before retrying the seed."
                        )
                    _prepare_seeded_home_dir(home_dir)
                    if pinned_fs.fd_real_path(home_fd) != witness:
                        raise PodError(
                            f"pod home {home_dir} changed while it was being prepared for "
                            "restart; refusing to boot any path now present at that name"
                        )
                    return False

            seed_mod.copy_fixture_into_witnessed_dir(scenario, home_dir)
            _prepare_seeded_home_dir(home_dir)
            if pinned_fs.fd_real_path(home_fd) != witness:
                raise PodError(
                    f"pod home {home_dir} changed while it was being seeded; "
                    "refusing to boot any path now present at that name"
                )
            seed_mod.publish_fixture_manifest_into_witnessed_dir(scenario, home_dir)
        except (SeedError, OSError) as exc:
            # The frame now covers the RESTART path too, where the home is a complete
            # one this seed did not write, so "a partial home may remain" would be
            # false there -- and `pod down` DELETES the home, which is the wrong
            # advice for a transient failure over state worth keeping.
            raise PodError(
                f"seeding pod {name!r} from scenario {scenario!r} failed: {exc}. "
                f"If the home at {home_dir} is incomplete, reclaim it with "
                f"`kirocrew pod down {name}` before retrying -- a restart failure "
                "leaves the existing home intact, so retry that before nuking it."
            ) from exc
    finally:
        if home_fd >= 0:
            os.close(home_fd)
        pinned_fs.close_all(fds)
    return True


def _seeded_scenario_in_dir(home_dir: Path) -> str | None:
    """Return the completion marker from a caller-created pod home, by name.

    The win32 twin of :func:`_seeded_scenario_from_fd`. It reads a marker this
    process wrote under a directory it created, and a link at the marker's own name
    is refused rather than followed.
    """
    marker = home_dir / seed_mod.FIXTURE_MANIFEST
    if pinned_fs.is_reparse_point(marker):
        return None
    try:
        return _fixture_name_from_manifest_text(marker.read_text(errors="replace")[: 64 * 1024])
    except OSError:
        return None


def _prepare_seeded_home_dir(home_dir: Path) -> None:
    """Finish pod-owned setup on win32, under a home this process created.

    The win32 twin of :func:`_prepare_seeded_home_fd`. Every path it touches is a
    direct child of the caller-witnessed home, and each is screened for a reparse
    point before it is read or written, because a by-name read that follows a link
    would import config from outside the pod.
    """
    config = home_dir / "config.json"
    if pinned_fs.is_reparse_point(config):
        raise PodError(f"seeded config.json is a link; refusing to read it: {config}")
    data: dict = {}
    if config.is_file():
        try:
            text = config.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeError) as exc:
            raise PodError(f"could not read seeded config.json: {exc}") from exc
        if len(text) > 1024 * 1024:
            raise PodError("seeded config.json exceeds the 1 MiB pod setup limit")
        try:
            loaded = json.loads(user_json.strip_utf8_bom(text))
        except ValueError as exc:
            raise PodError(f"seeded config.json is not valid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise PodError("seeded config.json must contain a JSON object")
        data = loaded

    runtime._apply_seed_config_floor(data)
    runtime.atomic_write(config, json.dumps(data, indent=2), fsync=True, mode=0o600)

    workspace = home_dir / "workspace"
    if pinned_fs.is_reparse_point(workspace):
        raise PodError(f"seeded workspace is a link; refusing to use it: {workspace}")
    workspace.mkdir(mode=0o700, exist_ok=True)


def seed_home_from_scenario(cfg: PodConfig, name: str, scenario: str) -> bool:
    """Populate pod *name* from *scenario* through a pinned home descriptor.

    The final home is created/opened relative to a pinned pod-root descriptor and
    every fixture entry is copied through that held directory. Nothing is
    published by renaming a deterministic staging name, so swapping a path entry
    cannot redirect writes into another pod. The fixture manifest is copied last
    and remains the completion marker: a failed partial copy is refused on the
    next ``up`` rather than treated as a completed seed.

    Windows reaches :func:`_seed_home_windows` instead, which states its own
    weaker-but-named guarantee: that platform has no ``dir_fd``, so a destination
    cannot be addressed relative to a held descriptor and the pinned walk this
    branch performs does not exist there. Every OTHER host without a pinned tree
    walk keeps the refusal below.
    """
    home_dir = cfg.home_dir(name)
    resolve_seed_scenario(scenario)

    if not pinned_fs.supports_pinned_tree_walk():
        if runtime.IS_WINDOWS:
            return _seed_home_windows(cfg, name, scenario, home_dir)
        raise PodError(
            "this host cannot pin a fixture copy to directory descriptors; "
            "refusing an unpinned pod seed"
        )

    try:
        root_fd = pinned_fs.create_and_open_dir_pinned(
            home_dir.parent,
            what="pod root",
            refusal=PodError,
        )
    except (OSError, PodError) as exc:
        if isinstance(exc, PodError):
            raise
        raise PodError(f"could not inspect or prepare pod home {home_dir}: {exc}") from exc

    home_fd = -1
    try:
        # Creating the home and opening it are two syscalls, and a removal landing
        # between them is an interleaving no ordering closes. The pair is re-run,
        # bounded, against the SAME pinned pod-root descriptor, but only for a
        # home THIS call created: a met home holds a prior seed's state, so its
        # removal is a loss to report, not a name to re-create empty and boot
        # over. Every report stays a ``PodError`` naming the home, this
        # function's error surface -- and names the real condition: blaming a
        # failed open on the home not being a plain directory reads a removal as
        # a planted file, a claim the code did not observe.
        lost: FileNotFoundError | None = None
        for _ in range(_CREATE_ATTEMPTS):
            ours = True
            try:
                os.mkdir(home_dir.name, 0o700, dir_fd=root_fd)
            except FileExistsError:
                ours = False
            except FileNotFoundError as exc:
                # The pinned pod ROOT is gone; nothing can be created inside an
                # unlinked directory, so further attempts would land here too.
                raise PodError(
                    f"the pod root holding {home_dir} was removed while the home "
                    "was being created in it; refusing to seed"
                ) from exc
            try:
                home_fd = os.open(home_dir.name, pinned_fs.dir_flags(), dir_fd=root_fd)
                break
            except FileNotFoundError as exc:
                if not ours:
                    raise PodError(
                        f"pod home {home_dir} already existed when this seed met it "
                        "and was removed before it could be opened, so whatever it "
                        "held is gone; refusing to re-create it empty"
                    ) from exc
                lost = exc
                continue
            except OSError as exc:
                raise PodError(
                    f"pod home {home_dir} is not a plain directory; refusing to seed it: {exc}"
                ) from exc
        else:
            raise PodError(
                f"pod home {home_dir} was removed between its creation and its "
                f"open, {_CREATE_ATTEMPTS} attempts in a row; refusing to seed"
            ) from lost
        try:
            entries = os.listdir(home_fd)
            if entries:
                recorded = _seeded_scenario_from_fd(home_fd)
                if recorded != scenario:
                    found = f"scenario {recorded!r}" if recorded else "no completion marker"
                    raise PodError(
                        f"pod home {home_dir} is populated but holds {found}, not "
                        f"requested scenario {scenario!r}; refusing to boot or "
                        "overwrite it. Run `kirocrew pod down "
                        f"{name}` before retrying the seed."
                    )
                _prepare_seeded_home_fd(home_fd)
                return False
            seed_mod.copy_fixture_into_dir_fd(scenario, home_fd)
            _prepare_seeded_home_fd(home_fd)
            seed_mod.publish_fixture_manifest(scenario, home_fd)
            held = os.fstat(home_fd)
            named = os.stat(home_dir.name, dir_fd=root_fd, follow_symlinks=False)
            if (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
                raise PodError(
                    f"pod home {home_dir} changed while it was being seeded; "
                    "refusing to boot any path now present at that name"
                )
        except (SeedError, OSError) as exc:
            # Same wording as the win32 twin, and for the same reason: this frame
            # also covers the RESTART path above, where the home is a complete one
            # this seed did not write, so "a partial home may remain" would be false
            # -- and `pod down` DELETES the home, which is the wrong advice for a
            # transient failure over state worth keeping.
            raise PodError(
                f"seeding pod {name!r} from scenario {scenario!r} failed: {exc}. "
                f"If the home at {home_dir} is incomplete, reclaim it with "
                f"`kirocrew pod down {name}` before retrying -- a restart failure "
                "leaves the existing home intact, so retry that before nuking it."
            ) from exc
    finally:
        if home_fd >= 0:
            os.close(home_fd)
        os.close(root_fd)
    return True


def seeded_scenario_in_home(cfg: PodConfig, name: str) -> str | None:
    """Return the fixture name recorded in a seeded pod home, if present.

    On win32 the home is held through :func:`platform_compat.pin_directory` for
    the read (no rename or delete of it or its ancestors while the handle lives,
    and a reparse point at its name is refused by the open itself) and the marker
    is read by name under it through :func:`_seeded_scenario_in_dir`, the same
    pair the win32 seed branch writes with. Every other platform reads the marker
    through the pinned home descriptor.
    """
    home = cfg.home_dir(name)
    if runtime.IS_WINDOWS:
        try:
            home_fd = pin_directory(home)
        except OSError:
            return None
        try:
            return _seeded_scenario_in_dir(home)
        finally:
            os.close(home_fd)
    try:
        home_fd = pinned_fs.open_dir_pinned(
            home,
            what="seeded pod home",
            refusal=PodError,
        )
    except (OSError, PodError):
        return None
    try:
        return _seeded_scenario_from_fd(home_fd)
    finally:
        os.close(home_fd)


def write_pod_config(home_dir: Path, seed: str) -> None:
    """Ensure the pod HOME exists (owner-only) with a tunnel-disabled config.json.

    Every pod — blank or seeded — gets a config with ``tunnel.enabled=False`` so
    "never grabs the live Slack identity" is guaranteed by config, not merely by
    the absence of ``SLACK_*`` in the inherited env. The HOME dir is ``0o700`` and
    ``config.json`` is ``0o600`` — the seeded config can carry provider tokens /
    API keys, which must not be world-readable on a shared host.

    The seeded ``tunnel.enabled=False`` is NOT by itself what keeps a pod from
    publishing. This function is create-only (it returns early when ``config.json``
    already exists), and the value stays rewritable afterwards by anything that
    composes config — a provider, a migration, a hand edit. The enforcement is
    ``--no-tunnel`` on the boot argv, re-asserted at every exec. A target checkout
    whose gateway cannot parse that flag does not get the guarantee: it keeps this
    seeded value and behaves exactly as it did before the flag existed. See ``boot``.
    """
    runtime._ensure_pod_dir(home_dir, what="pod home")
    # The pod's own workspace root (see build_pod_env's KIROCREW_WORKSPACE).
    # Created here so the gateway never falls back to the live workspace.
    runtime._ensure_pod_dir(home_dir / "workspace", what="pod workspace")
    dst_cfg = home_dir / "config.json"
    # The create-only guard is an LSTAT, not ``exists()``. ``exists()`` follows a
    # link, so a link planted at ``config.json`` pointing at any existing host file
    # read as "already configured" and the pod booted on the attacker's file. A link
    # here is refused outright rather than treated as either absent or present.
    # Junction-aware: a Windows junction cannot alias a FILE, but a live one at
    # this name answered True to ``exists()`` and False to ``is_symlink()``, so
    # the guard read it as "already configured" and the pod booted with a
    # directory where its config should be; a dangling one answered False to
    # both and the create-only write then landed on the surviving entry.
    if is_link_or_junction(dst_cfg):
        raise PodError(f"refusing to seed pod config: {dst_cfg} is a symbolic link or junction")
    if dst_cfg.exists():
        return
    sanitized = runtime.sanitized_seed_config(Path(seed)) if seed else None
    cfg_data = sanitized if sanitized is not None else {"tunnel": {"enabled": False}}
    # Create-only (the guard above): lock the temp down before any token-bearing
    # payload reaches the published name. write_text then chmod left the file at its
    # inherited DACL until the chmod returned, and the chmod itself was a no-op on
    # Windows -- which is why this stays ``atomic_write(restrict_to_owner=True)``
    # rather than moving to the pinned publisher: that helper applies a POSIX mode,
    # and this file carries provider tokens on every platform. The link the pinned
    # path would have refused is refused by the lstat above instead.
    runtime.atomic_write(
        dst_cfg,
        json.dumps(cfg_data, indent=2),
        restrict_to_owner=True,
    )


#: The two-file MCP OAuth grant PAIRS (``<sha256>.token.json`` /
#: ``<sha256>.registration.json``) that :mod:`kiro_crew.mcp_grant` owns are the
#: ONLY thing a pod's ``.aws/sso/cache`` ever holds, and ``pod down`` reclaims
#: them. Nothing is copied in from the host, so no host bearer token exists in
#: that tree for an agent shell to read.


def _staged_sign_in_dirs(os_home: Path) -> list[Path]:
    """Where an earlier release copied the host's kiro-cli sign-in into *os_home*.

    That release mirrored the host's kiro-cli and amazon-q identity stores
    (``.local/share/kiro-cli`` and its per-platform siblings) into the pod's OS
    home at each boot, for a kiro-cli child whose ``HOME`` was remapped there. No
    chat runs kiro-cli, so nothing in a pod reads those copies. The
    folder names come from ``identity_stores.store_mappings``, the table that
    staging read: ``staged_relative`` is the fixed default layout and depends on
    neither the home nor the environment passed in.
    """
    found: list[Path] = []
    for mapping in store_mappings(sys.platform, os_home, {}):
        path = os_home / mapping.staged_relative
        if path not in found:
            found.append(path)
    return found


def _entry_absent(path: Path) -> bool | None:
    """``True`` when *path* is missing, ``False`` when an entry is there, ``None`` when unknown.

    ``os.path.lexists`` answers ``False`` for a permission or I/O error as well,
    which would read an unreadable old copy as no copy and skip its warning.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return None
    return False


def _remove_tree_pinned_checked(target: Path) -> bool:
    """Remove *target* by descriptor, approved only when it is still *target*. POSIX."""

    def _approve(root_fd: int, _tree: pinned_fs.PinnedTree) -> str | None:
        real = pinned_fs.fd_real_path(root_fd)
        if real is None or Path(real) != target:
            return f"{target} is not where its name says ({real})"
        return None

    try:
        outcome = pinned_fs.remove_tree_pinned(
            str(target),
            what="stale kiro-cli sign-in copy",
            approve=_approve,
            refusal=PodError,
        )
    except (OSError, PodError):
        return False
    return outcome.removed


def _remove_by_name_windows(os_home: Path, target: Path) -> bool | None:
    """Remove *target* by name on win32, refusing a reparse point on the way down.

    Windows has no ``dir_fd``, so the store itself is removed by name, as
    ``cleanup_home`` removes a whole pod home. Each level from *os_home* down to
    *target* is screened before the level below it is looked up, so a junction
    planted there is neither followed into another tree nor traversed by the
    existence probe, and every level above *target* is then PINNED with
    ``pin_directory`` (opened without ``FILE_SHARE_DELETE``, refusing a reparse
    point) until the removal ends, so none of them can be renamed into a
    junction between the screen and the delete. A level that cannot be pinned
    removes nothing. ``None`` when a level is absent: there is no copy to remove.
    """
    fds: list[int] = []
    try:
        level = os_home
        parts = target.relative_to(os_home).parts
        for index, part in enumerate(parts):
            level = level / part
            absent = _entry_absent(level)
            if absent:
                return None
            if absent is None or is_link_or_junction(level):
                return False
            if index < len(parts) - 1:
                try:
                    fds.append(pin_directory(level))
                except OSError:
                    return False
        return platform_compat.rmtree_force(target, failures=[])
    finally:
        pinned_fs.close_all(fds)


def _remove_staged_sign_in_copies(os_home: Path, verified_root: str | None = None) -> None:
    """Delete the kiro-cli sign-in copy an earlier release left in *os_home*.

    Best-effort and never raises. The copy is a credential database that no
    sandbox mask covers, so a pod home that still holds one loses it at its next
    boot: ``pod up`` and ``pod restart`` of an existing pod both boot through
    :func:`_seed_pod_os_home`, as does a service-manager restart. A home whose pod
    is gone is removed whole by ``pod prune`` and ``pod down``. A copy that cannot
    be removed is named, and the boot goes on: the pod is then no worse off than
    under the release that made the copy.

    On POSIX *verified_root* is the kernel's name for the OS home the caller
    built and held through pinned descriptors, read from that descriptor. Every
    path removed here is spelled from it, never from a fresh ``resolve()`` of
    *os_home*: a name swapped to a link after the descriptors closed would carry
    a resolve into another tree, while the pinned walk refuses that link. Without
    it nothing is removed.
    """
    for target in _staged_sign_in_dirs(os_home):
        relative = target.relative_to(os_home)
        removed: bool | None
        if pinned_fs.supports_pinned_tree_walk():
            # With no kernel name for the OS home nothing is removed, and the
            # warning is printed only when a copy is there.
            absent = _entry_absent(Path(verified_root) / relative if verified_root else target)
            if absent:
                removed = None
            elif absent is None or verified_root is None:
                removed = False
            else:
                removed = _remove_tree_pinned_checked(Path(verified_root) / relative)
        elif runtime.IS_WINDOWS:
            removed = _remove_by_name_windows(os_home, target)
        else:
            removed = None if _entry_absent(target) else False
        if removed is None:
            continue
        if removed:
            print(
                "kirocrew-pod: removed the old kiro-cli sign-in copy at "
                f"os-home/{relative.as_posix()}"
            )
        else:
            print(
                f"kirocrew-pod: could not remove the old kiro-cli sign-in copy at {target}; "
                "it may still hold this computer's kiro-cli sign-in. Run "
                f"`kirocrew pod down {shell_quoted(os_home.parent.name)}` to remove the pod's whole home."
            )


def _pin_outermost_existing_windows(target: Path, *, what: str) -> tuple[int, Path]:
    """Pin the deepest ANCESTOR of *target* that already exists, before creating.

    The win32 stand-in for the anchor a ``dir_fd`` walk gets for free, and the one
    level :func:`_pin_created_dir_windows` cannot supply: it demands an
    already-pinned parent, so something has to pin the first one.

    ``platform_compat.pin_directory`` opens without ``FILE_SHARE_DELETE``, and
    that freezes the directory it opens AND every directory above it for the
    handle's lifetime — so pinning the deepest existing ancestor is what makes the
    whole chain above unrenamable while the levels below are created. Doing it in
    the other order is the hole this function closes: a by-name
    ``mkdir(parents=True)`` walks and creates through ancestors nothing is holding,
    so a same-UID process that swaps one between the screen and the first pin has
    the rest of the build land in its own tree.

    The open refuses to follow a reparse point, so a junction planted at the
    anchor's name fails the open rather than being pinned in its target's place.

    Returns the pin and the anchor it names. The caller creates every level from
    there down through :func:`_pin_created_dir_windows`, so no level is ever
    created under an unpinned parent.

    RESIDUAL: the anchor is still located BY NAME, and no witness can close that —
    a witness taken before the pin can only be compared against itself. What the
    pin rules out is a reparse point at the anchor and any rename of it or of
    anything above it from that moment on; what remains is a same-UID rename-swap
    landing in the instant before the pin, which is the operational-isolation
    boundary the pod threat model already records rather than a new one.
    """
    anchor = target.parent
    while not anchor.is_dir() and anchor != anchor.parent:
        anchor = anchor.parent
    if pinned_fs.is_reparse_point(anchor):
        raise PodError(
            f"refusing to build {what} under {anchor}: it is a symbolic link or a "
            "junction, so the path does not name the directory it appears to"
        )
    return pin_directory(anchor), anchor


def _pin_created_dir_windows(parent_fd: int, target: Path, *, what: str) -> int:
    """Create *target* under an already-pinned parent and return its own pin.

    The win32 stand-in for ``pinned_fs.create_and_open_dir_pinned``, which needs
    ``dir_fd`` and so cannot run here. Three steps, in this order, and the order
    is the guarantee: the parent is ALREADY pinned by the caller (so it can be
    neither renamed nor deleted, and neither can anything above it, for as long
    as that handle lives), the child name is screened with
    ``pinned_fs.is_reparse_point`` before it is created, and
    ``platform_compat.pin_directory`` then opens the child WITHOUT following a
    reparse point, so a junction planted at the name between the screen and the
    open fails the open instead of being pinned in its target's place.

    ``parent_fd`` is taken rather than read, so a caller that has not pinned the
    parent cannot reach this. A mode argument is deliberately absent: NTFS
    carries no POSIX mode, ``os.fchmod`` does not exist on this platform, and the
    ancestor pin plus the plane root's own ACL is what bounds who can reach the
    tree -- see the caller for what that costs.
    """
    if parent_fd < 0:  # pragma: no cover - caller bug, never a runtime state
        raise PodError(f"refusing to create {what} without a pinned parent")
    if pinned_fs.is_reparse_point(target):
        raise PodError(
            f"refusing to build {what} at {target}: it is a symbolic link or a junction, "
            "so the path does not name the directory it appears to"
        )
    target.mkdir(exist_ok=True)
    return pin_directory(target)


def _seed_pod_os_home_windows(os_home: Path) -> None:
    """Build the pod OS home on win32, stating what it proves and what it does not.

    **The guarantee, and the ORDER is the guarantee.** The deepest ancestor of
    *os_home* that already exists is screened for a reparse point and PINNED
    first, which freezes it and every directory above it for as long as the handle
    lives. Only then is each remaining level — down through *os_home* and on
    through ``.aws/sso/cache`` — created under the pin of the level above it and
    immediately pinned itself with ``platform_compat.pin_directory``, which opens
    without ``FILE_SHARE_DELETE`` and refuses to follow a reparse point, so a
    junction planted at a name fails the open rather than being pinned in its
    target's place. No level is created under a parent nothing is holding. Every
    handle is held until the whole tree exists, and they are closed in one place.

    The earlier order screened the ancestors by name and then walked them with
    ``mkdir(parents=True)``, taking its first pin at *os_home* itself: every level
    below obeyed "create under a pinned parent" and the outermost level, the only
    one with no parent pin to inherit, did not. A same-UID process that swapped an
    ancestor in that window had this function build the pod's whole OAuth grant
    corridor inside its directory and return normally — with no witness able to
    notice, since the witness compares a value only against itself.

    **The mode tightening is a no-op here, and that is stated rather than
    emulated.** The POSIX branch forces every level to ``0o700`` through
    ``os.fchmod``, which this platform does not implement, and NTFS carries no
    POSIX mode for it to set. What bounds who can reach this tree is the pod plane
    root's own ACL plus the ancestor pins above, not a mode bit. Do not "fix" this
    by calling ``os.chmod``: on Windows that touches only the read-only attribute,
    so it would read as a permission tightening while granting nothing.

    **The residual, named rather than implied.** Two things the pins do not do.
    They do not stop a same-UID process from writing INTO these directories, and
    they do not extend past this function: the pod gateway receives ``os_home`` as
    a path (``KIROCREW_OS_HOME``) and re-resolves it at its own open. And the
    anchor is still LOCATED by name, so a same-UID rename-swap landing in the
    instant before the first pin is not excluded — no witness closes that, because
    a witness taken before the pin can only be compared against itself. What the
    pin does exclude, from that moment on, is a reparse point at any level and any
    rename or delete of these directories or of anything above them. A pod home
    lives under a plane root only this user can write, so the residual is the same
    trust domain the OS already grants that user, and the same operational
    isolation the pod threat model records -- a pod is not protection from
    arbitrary same-UID processes.

    Raises :class:`PodError` when the tree cannot be built, and that refusal
    aborts the boot: the pod's MCP OAuth grants resolve under this directory, so
    an unverified one would put them outside the pod.
    """
    _refuse_reparse_chain(os_home)
    fds: list[int] = []
    try:
        try:
            # Pin BEFORE creating. The old order screened the ancestors by name
            # and then walked them with mkdir(parents=True), taking its first pin
            # only at ``os_home`` itself — so every level below obeyed "create
            # under a pinned parent" and the outermost one, the only level that
            # had no parent pin to inherit, did not. A same-UID process that
            # swapped an ancestor in that window had this function build the pod's
            # whole OAuth grant corridor inside its directory and return normally.
            anchor_fd, anchor = _pin_outermost_existing_windows(os_home, what="the pod OS home")
            fds.append(anchor_fd)
            # Create every remaining level from the anchor DOWN, each under the
            # pin of the level above it, so no directory is ever created under a
            # parent nothing is holding.
            target = anchor
            for part in os_home.relative_to(anchor).parts:
                target = target / part
                fds.append(_pin_created_dir_windows(fds[-1], target, what=f"pod OS home {part}"))
            for label in (".aws", "sso", "cache"):
                target = target / label
                fds.append(_pin_created_dir_windows(fds[-1], target, what=f"pod OS home {label}"))
        except OSError as exc:
            # The directory the pod's grants resolve under does not exist or is
            # not ours, so this is the same fail-closed case as a refused
            # component rather than a skippable seed.
            raise PodError(f"could not build the pod OS home under {os_home}: {exc}") from exc
        # Nothing host-derived is staged into ``<os-home>`` on any platform: the
        # ``.aws/sso/cache`` corridor holds only the pod's own MCP OAuth grants.
        # An old copy is removed while the pins above still hold *os_home* and
        # its ancestors, so none of them can be renamed into a junction meanwhile.
        _remove_staged_sign_in_copies(os_home)
    finally:
        pinned_fs.close_all(fds)


def _seed_pod_os_home(os_home: Path) -> None:
    """Build *os_home*, the pod's MCP OAuth grant tree, and copy nothing into it.

    ``build_pod_env`` exports this directory as ``KIROCREW_OS_HOME``, and
    ``config.paths.kiro_oauth_cache_home`` resolves the pod's own MCP OAuth grants
    (``mcp_grant``: mint, status, disconnect) under ``<os_home>/.aws/sso/cache``,
    so a grant made in a pod stays in the pod and ``pod down`` reclaims it. The
    tree is created EMPTY: nothing host-derived is ever copied in, kiro-cli's
    identity store included, and :func:`_remove_staged_sign_in_copies` deletes a
    copy of that store an earlier release left in an existing pod home.

    **Every component is created and opened through a PINNED no-follow
    descriptor, never by name.** This function runs again on every boot, so a
    name-based ``mkdir(parents=True)`` would follow a symlink planted at
    ``os-home`` (or at any component beneath it) and build the grant corridor
    wherever that link pointed, including an agent-readable workspace.
    ``pinned_fs.create_and_open_dir_pinned`` refuses a link at the component it
    creates and pins the parent chain first. This is the same discipline
    ``seed_home_from_scenario`` in this module already applies to a seeded home.

    **Raises PodError when the tree cannot be built through pinned no-follow
    descriptors, and that refusal must abort the boot** (``boot`` does exactly
    this). If a component is a planted symlink, booting anyway would point the
    pod's grant reads and writes at the link's target -- the machine-level grant
    store this tree exists to keep the pod out of. Removing an old sign-in copy,
    by contrast, is best-effort and never aborts the boot.

    Every component is chmodded to ``0o700`` rather than only the leaf, so no
    level of the grant corridor is group- or world-writable -- that is the
    narrowest replacement window the pinned primitives allow. The residual is a
    genuine TOCTOU: a same-UID process can still swap a component between this
    function returning and the gateway's own open. Per the recorded threat model a
    pod is operational isolation, not protection from arbitrary same-UID
    processes, so that window is documented rather than claimed closed.

    Windows reaches :func:`_seed_pod_os_home_windows` instead, which states its own
    narrower guarantee: that platform has no ``O_DIRECTORY``/``O_NOFOLLOW`` and no
    ``dir_fd``, so it pins each level with ``platform_compat.pin_directory`` (which
    blocks a rename or a delete of the directory and of everything above it, and
    refuses to follow a reparse point) and says plainly that the mode tightening
    has no equivalent there. Every OTHER host without a pinned walk keeps the
    refusal below.
    """
    if not pinned_fs.supports_pinned_walk():
        if runtime.IS_WINDOWS:
            _seed_pod_os_home_windows(os_home)
            return
        # No O_DIRECTORY/O_NOFOLLOW on this platform, so the tree cannot be built
        # through pinned no-follow descriptors. REFUSE rather than fall back to a
        # by-name build: the unverified directory would still become where the
        # pod's grants resolve, so this is raised, not returned, and the boot stops.
        raise PodError(
            f"pod OS home {os_home} needs O_DIRECTORY/O_NOFOLLOW descriptors to be "
            "built safely and this platform provides none"
        )
    fds: list[int] = []
    try:
        # Each level is created through its PINNED parent, so a link planted at
        # any component is refused instead of followed. Passing the full path
        # per level is deliberate: create_and_open_dir_pinned pins the whole
        # ancestor chain itself and creates only the final component.
        try:
            target = os_home
            for label in ("os-home", ".aws", "sso", "cache"):
                if label != "os-home":
                    target = target / label
                fds.append(
                    pinned_fs.create_and_open_dir_pinned(
                        target, what=f"pod OS home {label}", refusal=PodError
                    )
                )
                # Tighten EVERY level, not just the leaf: a group-writable
                # ancestor is a replacement window for the grants below it.
                os.fchmod(fds[-1], stat.S_IRWXU)
        except OSError as exc:
            # ENOSPC/EACCES/EIO building the tree. The directory the pod's grants
            # resolve under does not exist or is not ours, so this is the same
            # fail-closed case as a refused component, not a skippable seed.
            raise PodError(f"could not build the pod OS home under {os_home}: {exc}") from exc
        # NOTHING host-derived is staged into `<os-home>`. `.aws/sso/cache` is
        # created (above, pinned and 0o700) for the pod's own MCP OAuth grants,
        # and that is ALL it ever holds. Copying the host's SSO tokens or its
        # identity store in would make host bearer tokens readable to any agent
        # shell in the pod, so there is no copy rather than a hidden one.
        # Read while the OS home is still pinned: the old copy's removal below is
        # spelled from this name, not from a later resolve of *os_home*.
        verified_root = pinned_fs.fd_real_path(fds[0])
    finally:
        pinned_fs.close_all(fds)
    _remove_staged_sign_in_copies(os_home, verified_root)


def resolved_pod_home(cfg: PodConfig, name: str) -> Path:
    """Pod *name*'s HOME as :func:`cleanup_home` reports it.

    Teardown messages must agree on one spelling of the path. ``pod_home`` returns
    it unresolved, while ``cleanup_home`` resolves before deleting (its safety
    check needs the real parent), so quoting both in one failure read as two
    different directories wherever ``$HOME`` is a symlink — which is the default
    layout on a dev desktop.
    """
    try:
        return (cfg.pod_root / name).resolve()
    except OSError:
        return runtime.pod_home(cfg, name)


def left_behind_homes(
    cfg: PodConfig, *, live: set[str] | None = None, strict: bool = False
) -> list[Path]:
    """Pod HOMEs left on disk with no live pod and no installed definition, in use or not.

    Reachable on BOTH platforms, because neither reclaims from a post-stop service
    hook (see :func:`stop_pod`): a pod that goes away without an explicit ``down``
    (a crash, a raw ``systemctl --user stop`` / ``launchctl bootout``, a host
    reboot) leaves its isolated HOME behind. :func:`orphan_homes` keeps the ones
    nothing is seen using; ``pod ls --json --orphans`` reports every one with that
    verdict, so a caller also learns which home something still uses.

    *live* is the set of running pod names when the caller has already read it, so one
    listing judges its pods and its homes from a single read. A pod root that cannot be
    listed has no homes, unless *strict*: then only a missing root has none, and any
    other listing error raises :class:`OSError`, so "none" and "could not look" differ.
    """
    try:
        # never follow a link: a link under pod_root can point at a LIVE
        # pod's HOME (or anywhere), and everything downstream of this
        # enumeration treats the NAME as the directory it will judge and
        # delete. A real pod HOME is always created as a plain directory.
        # Junction-aware, not ``is_symlink()``: on unelevated Windows the only
        # link a same-user writer CAN plant is a directory junction, which
        # answers True to ``is_dir()`` and False to ``is_symlink()`` -- so an
        # ``is_symlink()`` filter listed exactly the planted alias as an
        # orphan, and the operator's `pod down <alias>` then judged the live
        # sibling it points at. Link test FIRST: it is an lstat, so a link is
        # rejected before ``is_dir()`` would stat THROUGH it -- on Windows a
        # link whose target is a UNC share turns that stat into an outbound
        # SMB connection that authenticates as this process.
        entries = [p for p in cfg.pod_root.iterdir() if not is_link_or_junction(p) and p.is_dir()]
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []
    if live is None:
        live = runtime.active_names(cfg)
    out = []
    for p in entries:
        if p.name.startswith("."):
            continue
        if p.name in live:
            continue
        # macOS writes a per-pod plist at `up` and drops it at `down`, so its
        # presence means the pod is installed rather than orphaned. Windows does
        # the same with its per-pod `.cmd` wrapper. systemd's template unit is
        # machine-wide, so there the pod's own evidence says whether it is live.
        if runtime.IS_MACOS and launchd.plist_path(cfg, p.name).exists():
            continue
        if runtime.IS_WINDOWS and win_backend.task_script_path(cfg, p.name).exists():
            continue
        out.append(p)
    return out


def orphan_homes(cfg: PodConfig) -> list[str]:
    """The names of the :func:`left_behind_homes` nothing is seen using.

    Reported rather than deleted so the operator decides, and so the delete still
    routes through :func:`cleanup_home`'s re-validation via ``kirocrew pod down <name>``.
    """
    return sorted(p.name for p in home_liveness.unused(left_behind_homes(cfg)))


#: How many times :func:`cleanup_home` re-attempts the removal, and how long it
#: pauses between attempts. Windows releases a dead process's handles
#: ASYNCHRONOUSLY, so the instant after a gateway exits its HOME is still
#: undeletable even though nothing is running: MEASURED on a native host, killing
#: a holder and deleting immediately leaves the tree in place, and a retry clears
#: it on the SECOND attempt (~100 ms later). A control with no holder deletes on
#: the first attempt, and a holder that is still ALIVE survives every attempt — so
#: this absorbs the OS's release latency without weakening the survivor check
#: below, which still reports a tree that genuinely cannot be reclaimed.
_HOME_RECLAIM_ATTEMPTS = 10


_HOME_RECLAIM_PAUSE_SECS = 0.1


def _rmtree_bounded(unresolved: Path) -> bool:
    """Remove *unresolved* by NAME, retrying while the OS releases handles.

    Returns True when the entry is gone. Always deletes by the unresolved name for
    the reason the caller documents (a swap to a symlink mid-delete must make
    ``rmtree`` refuse rather than follow), and re-checks with ``lexists`` so an
    entry swapped to a dangling link is not mistaken for a clean reclaim.

    Through :func:`platform_compat.rmtree_force`: a HOME holds the git clones its
    gateway adopts apps from (``app-sources``), and Windows refuses to unlink git's
    read-only packs.
    """
    for attempt in range(_HOME_RECLAIM_ATTEMPTS):
        platform_compat.rmtree_force(unresolved, failures=[])
        if not os.path.lexists(unresolved):
            return True
        if is_link_or_junction(unresolved):
            # A swap happened; retrying cannot help and must not be attempted —
            # the caller reports the link itself as the residue. Junction-aware
            # for the same reason as the pre-check in cleanup_home: stdlib rmtree
            # refuses a junction root exactly as it refuses a symlink, so the
            # retry loop would otherwise spin its whole window on an entry that
            # can never be reclaimed.
            return False
        if attempt + 1 < _HOME_RECLAIM_ATTEMPTS:
            time.sleep(_HOME_RECLAIM_PAUSE_SECS)
    return not os.path.lexists(unresolved)


#: What :func:`cleanup_home` returns when part of a macOS HOME survives under another name.
HOME_STRANDED = 3


def _reclaim_under_lock(home: Path) -> int:
    """Reclaim a macOS HOME without writing to its gateway lock file.

    Lock the directory itself so a gateway cannot start on that tree while it
    is renamed, deleted or restored. Delete only under the temporary pod name:
    a new HOME at the original name belongs to its creator. Return 0 on deletion,
    1 if the remaining tree gets its name back, or HOME_STRANDED if it cannot.
    A busy directory, a lock that cannot be measured, or a failed initial open
    or rename raises OSError.

    shortcut: when the filesystem cannot lock a directory, reclamation relies
    on the caller's preceding gateway.lock check. That check cannot exclude a
    later start; use a shared lock supported by the filesystem if needed there.
    """
    aside = home.with_name(f"{home.name[:40]}.reclaim-{secrets.token_hex(4)}")
    with contextlib.ExitStack() as stack:
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        try:
            locked = platform_compat.try_acquire_lock_or_raise(fd, exclusive=True)
        except OSError as exc:
            # Only a filesystem without directory locks goes on, on the caller's
            # gateway.lock check. Any other failure cannot tell, so the HOME stays.
            if exc.errno not in gateway_lock._NO_DIRECTORY_LOCK_ERRNOS:
                raise
        else:
            if not locked:
                raise OSError("the HOME directory is locked")
            stack.callback(platform_compat.release_lock, fd)
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        if not mode & stat.S_IWUSR:
            # macOS refuses to rename a directory its owner cannot write to. A HOME
            # that survives gets its own mode back; a deleted one may refuse it.
            def set_mode(value: int) -> None:
                with contextlib.suppress(OSError):
                    os.fchmod(fd, value)

            stack.callback(set_mode, mode)
            set_mode(mode | stat.S_IWUSR)
        home.rename(aside)  # rename-ok: macOS only, under the directory lock
        if _rmtree_bounded(aside):
            return 0
        try:
            try:
                # Absolute names ignore the descriptors, so a pod root that may
                # be written but not listed still gives the HOME its name back.
                platform_compat.rename_noreplace(
                    aside.absolute(), home.absolute(), src_dir_fd=-1, dst_dir_fd=-1
                )
            except NotImplementedError:
                platform_compat.publish_dir_noreplace(aside, home)
        except OSError:
            home = aside
    print(
        f"pod cleanup did not fully remove {home}: still present "
        f"({', '.join(_surviving_entries(home))})"
    )
    return HOME_STRANDED if home == aside else 1


def cleanup_home(cfg: PodConfig, name: str) -> int:
    """Delete pod *name*'s isolated HOME and report whether it is really gone.

    Routed through Python (not a raw ``rm -rf {pod_root}/<name>``) because the rm
    safety must NOT rely on a service manager's instance-name semantics: a systemd
    ``%i`` cannot contain ``/`` but CAN be ``..``, and the template unit is a
    standalone artifact that bypasses the CLI's ``validate_name``. Re-validate the
    name and confirm the target is a direct child of pod_root before deleting, so
    teardown can never escape to ``$HOME`` or a parent.

    Returns 0 only when the directory is gone afterwards. The removal never raises
    — it must not, since a partially-removed tree is still progress — so it is
    silent, and it is RETRIED within a bounded window
    because on Windows the handles of a process that has already exited are
    released asynchronously: the delete that runs immediately after a gateway goes
    away can fail on a tree nothing is using. A tree that survives the whole window
    (a live process holds it, or recreated it in append mode right behind the
    delete) returns 1 and names what is left. Without that check a caller cannot
    tell a reclaimed HOME from a swallowed failure; without the retry it cannot
    tell a locked HOME from a slow one.

    On macOS the delete holds the HOME's directory lock (:func:`_reclaim_under_lock`).
    """
    try:
        runtime.validate_name(name)
    except PodError:
        print(f"refusing pod cleanup for invalid instance name {name!r}")
        return 2
    root = cfg.pod_root.resolve()
    unresolved = cfg.pod_root / name
    # Refuse to delete THROUGH a link: resolving first lets a link planted
    # under pod_root pass the containment check below while the tree it names
    # lives elsewhere — including another, live pod's HOME. A real pod HOME is
    # always created as a plain directory, so a link here is never ours to follow.
    # Junction-aware, because on unelevated Windows a junction is the only link a
    # same-user writer can plant, and ``is_symlink()`` answers False for it: the
    # alias then resolved to the live sibling, passed containment, and the
    # failure below was reported as "something is still writing there" instead
    # of as the planted link it was.
    if is_link_or_junction(unresolved):
        print(f"refusing pod cleanup: {unresolved} is a symlink or junction, not a pod HOME")
        return 2
    target = unresolved.resolve()
    if target == root or target.parent != root:
        print(f"refusing pod cleanup: {target} is not a pod dir under {root}")
        return 2
    if runtime.IS_MACOS:
        if not os.path.lexists(unresolved):
            return 0
        try:
            return _reclaim_under_lock(unresolved)
        except OSError as exc:
            print(f"refusing pod cleanup: {unresolved} was NOT deleted: {exc}")
            return 1
    # Delete by the UNRESOLVED name, never the resolved target: between the
    # symlink pre-check above and this call the entry can be swapped for a
    # symlink (check-to-use race), and rmtree on the RESOLVED path would then
    # delete the live sibling the link points at. rmtree itself refuses a
    # top-level symlink, so deleting by name makes the swap harmless — nothing
    # is removed and the survivor check below reports the failure.
    #
    # Bounded RETRY, because "still there" and "cannot be reclaimed" are not the
    # same state on Windows: handles of a process that has already exited are
    # released asynchronously, so the delete that runs immediately after a gateway
    # goes away fails on a tree nothing is using. See _rmtree_bounded for the
    # measurement. A tree a LIVE process holds survives every attempt and still
    # reports below, so no failure is hidden — only the OS's own latency is.
    if _rmtree_bounded(unresolved):
        return 0
    # Verify by the ENTRY itself, never the resolved target: an entry swapped
    # to a DANGLING symlink during the delete makes rmtree refuse silently
    # (rmtree_force never raises), and the resolved target of a dangling
    # link does not exist — so a target-existence check would report a clean
    # reclaim while the link remains as residue that orphan_homes (which
    # skips symlinks) can never surface again.
    if is_link_or_junction(unresolved):
        # Swapped to a link mid-delete: rmtree refused it (correctly), and
        # the link itself is the residue — name it rather than the target.
        print(
            f"pod cleanup did not remove {unresolved}: the entry is now a "
            "symlink or junction, which teardown refuses to follow — remove it by hand"
        )
        return 1
    survivors = _surviving_entries(target)
    print(
        f"pod cleanup did not fully remove {target}: still present "
        f"({', '.join(survivors)}) — either something is still writing there or "
        "the tree cannot be unlinked (permissions)"
    )
    return 1


def _surviving_entries(target: Path, limit: int = 5) -> list[str]:
    """Names of the first few entries left under a HOME that survived teardown.

    Diagnostics only: the point is to name a culprit ("security_events.jsonl")
    rather than report a bare failure, so an unlistable directory degrades to the
    directory itself instead of raising inside teardown.
    """
    try:
        names = sorted(p.name for p in target.iterdir())
    except OSError:
        return [target.name]
    if not names:
        return [f"{target.name} (empty)"]
    if len(names) > limit:
        return [*names[:limit], f"… +{len(names) - limit} more"]
    return names
