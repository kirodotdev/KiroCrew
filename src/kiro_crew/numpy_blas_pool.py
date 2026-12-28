"""Load numpy with a one-thread OpenBLAS pool, for the gateway process.

numpy's bundled OpenBLAS sizes its worker pool once, when the library loads:
one thread per core, unless a variable it reads names another size. The
gateway's array maths is matrix-vector products of a few hundred to a few
thousand rows by about a thousand dimensions. OpenBLAS spreads a product of
that size over the pool, and after it every worker spins for a while looking
for more work. A gateway that scores vectors a few times a second therefore
keeps one core per worker busy, and on a host that is already loaded each
product takes longer than it would on one thread.

The pool size is passed for the duration of the import only and is not left in
``os.environ``. Every agent, MCP server and shell the gateway starts inherits
that mapping, and a numpy workload a person runs through an agent keeps the
pool size it would have anywhere else.
"""

from __future__ import annotations

import os

__all__ = ["load_numpy_single_threaded"]

#: The variable that sizes the pool, then the two older names OpenBLAS falls
#: back to, in the order it reads them.
_POOL_SIZE_VARS = ("OPENBLAS_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS")


def load_numpy_single_threaded() -> None:
    """Import numpy so that its OpenBLAS pool has one thread in THIS process.

    Called by the gateway command before anything else imports numpy, and
    while nothing starts a child, which would inherit the variable: the process
    has one thread by then, or (a staged start) the ones it has start none. A
    later ``import numpy`` anywhere in the process finds the library loaded and
    its pool already sized.

    An operator's own value for any name in ``_POOL_SIZE_VARS`` wins: nothing is
    set, and numpy reads that value when it loads. Without numpy this does
    nothing, as the modules that use it do. A numpy build that is not linked
    against OpenBLAS ignores the variable.
    """
    if any(name in os.environ for name in _POOL_SIZE_VARS):
        return
    os.environ[_POOL_SIZE_VARS[0]] = "1"
    try:
        import numpy  # noqa: F401
    except ImportError:
        pass
    finally:
        os.environ.pop(_POOL_SIZE_VARS[0], None)
