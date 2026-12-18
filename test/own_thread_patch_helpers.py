"""Patch a process-wide ``os`` function for the test's own thread only.

``patch("os.kill")`` replaces ``os.kill`` for every thread of the pytest worker. A
signal another thread sends inside the ``with`` block lands in the test's mock, so a
not-called or exact-call assert fails on a call the code under test never made, and
that thread's real signal is dropped, leaving its child running. A faked
``os.getpgid`` hands that thread a made-up group to signal as well.

:func:`patch_on_this_thread` installs a fake that answers the thread which entered it
and passes every other thread's call to the real function. It yields the mock that
recorded only that thread's calls, which is the one the test asserts on.
"""

from __future__ import annotations

import importlib
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch


@contextmanager
def patch_on_this_thread(
    target: str, *, create: bool = False, **mock_kwargs: Any
) -> Iterator[MagicMock]:
    """Patch *target* (for example ``"os.kill"``) for the calling thread; yield its mock.

    *mock_kwargs* configure the yielded mock (``return_value``, ``side_effect``), and
    *create* is ``patch()``'s. The object installed at *target* is a ``Mock`` too, so a
    fixture that checks ``isinstance(os.kill, Mock)`` still sees a fake. A name the
    platform lacks (``os.killpg`` on Windows, with ``create=True``) has no real function
    to pass to, so every thread's call reaches the mock.
    """
    module_name, _, name = target.rpartition(".")
    real = getattr(importlib.import_module(module_name), name, None)
    owner = threading.get_ident()
    fake = MagicMock(**mock_kwargs)

    def route(*args: Any, **kwargs: Any) -> Any:
        if real is None or threading.get_ident() == owner:
            return fake(*args, **kwargs)
        return real(*args, **kwargs)

    with patch(target, side_effect=route, create=create):
        yield fake
