"""A read-only seal below a spawn's own private window holds once the window is bound.

A private window is bound back from a stage the launcher takes before any seal exists, and
that bind carries no mount from below it. So a seal whose path falls inside the window -- a
gateway checkout's ``.git/config``, or a ``KIRO_HOME``'s Bot-move ledger, kept inside the
spawn's scratch window -- would end up under the window's bind and writable. The launcher
places the pins and seals below a window again once that window is bound. This reads that
order off the mounts its own stages make, through the shared harness's stand-in libc.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)

from test_sandbox_launcher_program import CoveringLibc, launch, payload, refusal  # noqa: E402

from kiro_crew import sandbox_launcher_program as program  # noqa: E402

_MS_RDONLY = 1
_MS_REMOUNT = 32
_MS_BIND = 4096
_MS_REC = 16384


def test_a_seal_below_a_private_window_is_pinned_and_sealed_again_on_the_window(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve() / "crew" / "scratch"
    own = root / "runtime-own"
    git_dir = own / "checkout" / ".git"
    git_dir.mkdir(parents=True)
    config = git_dir / "config"
    config.write_text("[core]\n", encoding="utf-8")
    libc = CoveringLibc()
    run = launch(
        tmp_path,
        payload(
            sensitive_dirs=[str(root)],
            private_dirs=[str(own)],
            parent_pins=[str(own / "checkout"), str(git_dir)],
            readonly_dirs=[str(config)],
        ),
        libc=libc,
    )

    assert refusal(program.place_masks, run) is None

    window = next(
        i
        for i, call in enumerate(libc.calls)
        if call.target_path == str(own) and call.flags == _MS_BIND
    )
    after = libc.calls[window + 1 :]
    assert any(
        call.target_path == str(git_dir) and call.flags == _MS_BIND | _MS_REC for call in after
    ), "the seal's parent was not pinned again on the window, so it can be renamed away"
    assert any(
        call.target_path == str(config) and call.flags & _MS_REMOUNT and call.flags & _MS_RDONLY
        for call in after
    ), "the seal was not placed again on the window, so the window's bind leaves it writable"
