"""The gateway's start-up files and import directories, sealed read-only to children.

The files the gateway's own interpreter loads at start-up (``pyvenv.cfg``, the venv
entry script, the interpreter and its launcher, the path configuration and
customization files in ``site-packages``), the ``site-packages`` directories it
imports from, and its provisioned-accelerator prefix ``<data home>/gateway-site``.
Each resolver names only what exists now, in both spellings. One of the owners
``kiro_crew.sandbox`` is carved into: every name here stays readable and patchable as
``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import functools
import os
import sys

#: The console-script name the gateway's launcher runs: the venv ``bin`` entry script
#: and the ``~/.local/bin`` launcher share it.
_LAUNCHER_NAME: str = "kirocrew"


def startup_surface_targets_for(
    prefix: str,
    executable: str,
    site_dirs: tuple[str, ...],
    local_bin: str,
) -> list[str]:
    """The gateway's start-up files to seal read-only for every sandboxed child.

    These are the files the gateway's own interpreter loads at start-up. The installer
    and the gateway's updater own them:

    * ``<prefix>/pyvenv.cfg`` -- locates the base interpreter and prefix;
    * the path configuration files and the customization modules already present in a
      ``site-packages`` on the path, which the ``site`` module loads at start;
    * the venv ``bin`` entry script ``<bin>/kirocrew`` that the user and the service run;
    * the interpreter that script runs: the running executable and the ``python``,
      ``python3`` and ``python3.X`` names in ``<bin>``, each with its canonical target;
    * ``~/.local/bin/kirocrew`` and, when it is a symlink, its target -- the command on
      ``PATH``.

    The ``site-packages`` entries are also covered by
    :func:`_resolved_site_package_dir_targets`, which makes the whole directory
    read-only; listing them here too is a file-level floor. Provisioning writes only to
    directories outside these (:mod:`kiro_crew.sandbox_site_prefix`).

    Only paths that EXIST now: an absent file cannot be bind-mounted read-only, and the
    seal is a file-by-file floor. Lexical only, so it never stats here; the resolver
    (:func:`_resolved_startup_surface_targets`) adds the canonical spelling and the
    existence check. Returns the lexical spellings in a stable order.
    """
    bin_dir = os.path.dirname(os.path.abspath(executable))
    targets: list[str] = [os.path.normpath(os.path.join(prefix, "pyvenv.cfg"))]
    for site_dir in site_dirs:
        if not site_dir:
            continue
        targets.append(os.path.normpath(os.path.join(site_dir, "sitecustomize.py")))
        targets.append(os.path.normpath(os.path.join(site_dir, "usercustomize.py")))
    targets.append(os.path.normpath(os.path.join(bin_dir, _LAUNCHER_NAME)))
    # The interpreter the entry script's shebang names: the running executable and the
    # venv's ``python`` / ``python3`` / ``python3.X`` names beside it (the resolver adds
    # each one's canonical target).
    if executable:
        targets.append(os.path.normpath(os.path.abspath(executable)))
    major, minor = sys.version_info[:2]
    for name in ("python", f"python{major}", f"python{major}.{minor}"):
        targets.append(os.path.normpath(os.path.join(bin_dir, name)))
    if local_bin:
        targets.append(os.path.normpath(os.path.join(local_bin, _LAUNCHER_NAME)))
    return list(dict.fromkeys(targets))


def _existing_pth_files(site_dirs: tuple[str, ...]) -> list[str]:
    """Every ``*.pth`` file that exists now in *site_dirs*, both spellings."""
    found: list[str] = []
    for site_dir in site_dirs:
        if not site_dir:
            continue
        try:
            names = sorted(os.listdir(site_dir))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".pth"):
                continue
            path = os.path.normpath(os.path.join(site_dir, name))
            found.append(path)
    return found


def _gateway_site_dirs() -> list[str]:
    """The ``site-packages`` directories the running interpreter reads, normalized.

    The user site is included only when this interpreter enables it
    (``site.ENABLE_USER_SITE`` is True); a venv interpreter does not, so the
    operator's own user site stays as it is.
    """
    import site

    site_dirs: list[str] = []
    try:
        site_dirs.extend(site.getsitepackages())
    except Exception:
        pass
    if getattr(site, "ENABLE_USER_SITE", False) is True:
        user_site = site.getusersitepackages() if hasattr(site, "getusersitepackages") else ""
        if isinstance(user_site, str) and user_site:
            site_dirs.append(user_site)
    return list(dict.fromkeys(os.path.normpath(d) for d in site_dirs if d))


@functools.lru_cache(maxsize=1)
def _resolved_startup_surface_targets() -> tuple[str, ...]:
    """The running gateway's start-up files, each sealed read-only for every sandboxed
    child, in both spellings and only where the file exists now.

    Computed once per process: the gateway's interpreter and launcher do not move under
    a running gateway, and caching keeps the ``listdir`` and ``realpath`` calls off every
    later spawn. Never raises.
    """
    import sys

    try:
        prefix = sys.prefix
        executable = sys.executable or ""
        site_dirs = _gateway_site_dirs()
        local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin")
    except Exception:
        return ()

    lexical = startup_surface_targets_for(
        prefix, executable, tuple(site_dirs), local_bin
    ) + _existing_pth_files(tuple(site_dirs))

    spellings: list[str] = []
    for target in lexical:
        try:
            if not os.path.lexists(target):
                continue
        except OSError:
            continue
        spellings.append(target)
        try:
            real = os.path.realpath(target)
        except (OSError, ValueError):
            continue
        if real != target:
            spellings.append(real)
    return tuple(dict.fromkeys(spellings))


def site_package_dir_targets_for(site_dirs: tuple[str, ...]) -> list[str]:
    """The ``site-packages`` directories to seal read-only for every sandboxed child.

    The gateway imports from these directories and loads its start-up configuration from
    them; the installer and the gateway's own updater own them. The whole directory is
    read-only to sandboxed children, so every file in it, present or new, is covered.

    Provisioned accelerators are promoted by the gateway into its own prefix
    (:mod:`kiro_crew.sandbox_site_prefix`), which it puts on ``sys.path`` after these
    directories, so no sandboxed step needs to write here. The gateway process itself is never wrapped,
    so the installer and the updater keep writing these directories.

    Lexical only (never stats here); the resolver adds the canonical spelling and the
    exists-and-is-a-directory check. Returns the normalized spellings in a stable order.
    """
    return list(dict.fromkeys(os.path.normpath(d) for d in site_dirs if d))


def _ensure_enabled_user_site() -> None:
    """Create the user ``site-packages`` when this interpreter reads it and it is absent.

    A read-only rule needs an existing directory, and pip creates this one on demand, so
    creating it here (owner-only, empty) is what pip's own first ``--user`` install would
    do. A no-op for a venv interpreter. Never raises.
    """
    import site

    try:
        if getattr(site, "ENABLE_USER_SITE", False) is not True:
            return
        user_site = site.getusersitepackages() if hasattr(site, "getusersitepackages") else ""
        if isinstance(user_site, str) and user_site:
            os.makedirs(user_site, mode=0o700, exist_ok=True)
    except Exception:
        pass


@functools.lru_cache(maxsize=1)
def _resolved_site_package_dir_targets() -> tuple[str, ...]:
    """The running gateway's ``site-packages`` directories, each sealed read-only for
    every sandboxed child, in both spellings and only where the directory exists now.

    Computed once per process: the gateway's ``site-packages`` do not move under a running
    gateway. The user site, when this interpreter reads it, is created first (owner-only)
    so the directory rule covers it from the first spawn. Never raises.
    """
    try:
        site_dirs = _gateway_site_dirs()
    except Exception:
        return ()
    _ensure_enabled_user_site()

    spellings: list[str] = []
    for target in site_package_dir_targets_for(tuple(site_dirs)):
        try:
            if not os.path.isdir(target):
                continue
        except OSError:
            continue
        spellings.append(target)
        try:
            real = os.path.realpath(target)
        except (OSError, ValueError):
            continue
        if real != target and os.path.isdir(real):
            spellings.append(real)
    return tuple(dict.fromkeys(spellings))


@functools.lru_cache(maxsize=1)
def _resolved_gateway_site_targets() -> tuple[str, ...]:
    """The gateway-owned provisioning prefix, sealed read-only for every sandboxed child.

    ``<data home>/gateway-site`` (:func:`kiro_crew.sandbox_site_prefix.gateway_site_prefix`)
    is where the gateway unpacks hash-verified wheels and imports from, so a sandboxed
    child must not be able to write it. Sealed exactly like the ``site-packages``
    directories, on the same read-only floor, at every tier. Both spellings, and only
    when the directory exists (the start-of-process hook creates it, so it is present
    before any spawn). Computed once: the data home does not move under a running
    gateway. Never raises.
    """
    try:
        from kiro_crew.sandbox_site_prefix import gateway_site_prefix

        prefix = os.path.normpath(str(gateway_site_prefix()))
    except Exception:
        return ()
    spellings: list[str] = []
    try:
        # The gateway owns this root; create it so the rule covers it from the first
        # spawn even if the start-up hook could not.
        os.makedirs(prefix, mode=0o700, exist_ok=True)
    except OSError:
        pass
    try:
        if not os.path.isdir(prefix):
            return ()
    except OSError:
        return ()
    spellings.append(prefix)
    try:
        real = os.path.realpath(prefix)
    except (OSError, ValueError):
        real = prefix
    if real != prefix and os.path.isdir(real):
        spellings.append(real)
    return tuple(dict.fromkeys(spellings))
