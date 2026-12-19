"""Whether the restore target's own gateway could be listening on a port nothing named.

The restore guard probes ports two ways: ports a positive source names for the target home
(an operator override, the home's ``dashboard.url``, its verified run marker), and the
default port, reached either as the client chain's fall-through or as the import-time floor.
The default port belongs to every home that names nothing, so a listener there proves only
that SOME gateway runs, maybe another home's. :func:`home_may_serve_port` is the evidence
the guard asks for before it counts such a port: the target is the default home itself, or
the target home's ``run/`` dir records a gateway on that port (a marker, a pid sidecar
or the port's credential file, which a gateway writes at boot and a crash leaves behind,
so a stale one errs toward refusing).
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.config.paths import CONFIG_DIR_LEAF, KIRO_BASE_DIR_NAME, config_dir
from kiro_crew.instances import run_marker


def _target_is_default_home() -> bool:
    """True when the restore writes into ``~/.kiro/crew``, or when that cannot be told.

    An unresolvable home reads as the default one, so the guard keeps probing.
    """
    try:
        default = Path.home() / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF
        return config_dir().resolve() == default.resolve()
    except (OSError, RuntimeError):
        return True


def home_may_serve_port(port: int) -> bool:
    """True when the target home's gateway could be the listener on *port*.

    The marker and pid sidecar are written best-effort under a file lock, so a home
    on a filesystem with no working locks may boot without them. The port's
    credential file, ``run/gateway-<port>.secret``, is written on every boot, so it
    is checked too; an unreadable ``run/`` reads as a match, so the guard keeps probing.
    """
    if _target_is_default_home():
        return True
    if port in run_marker.marker_ports() or run_marker.read_pid(port) is not None:
        return True
    try:
        # Composed here, not via run_marker.secret_path: that creates run/ and
        # re-tightens its mode, and a restore preview must not change the home.
        return (
            config_dir() / run_marker.RUN_DIR_NAME / run_marker.secret_file_name(port)
        ).exists()
    except OSError:
        return True
