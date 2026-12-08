"""``require_pinned_wheel_for_host``: a host outside the pinned wheels gets a reason.

faiss-cpu 1.16.0 ships macOS 15 and glibc 2.27 wheels only, so a macOS 14 host has no
pinned wheel and the download would end on pip's "no matching distribution". The
check names the platform before the download starts. The host's tags are pinned here,
so the answer does not depend on the machine running the test.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew import provisioning_wheels
from kiro_crew.provisioning_wheels import NoPinnedWheel, require_pinned_wheel_for_host
from packaging.tags import Tag


def _host(*tags: tuple[str, str, str]):
    return patch("packaging.tags.sys_tags", lambda: iter([Tag(*t) for t in tags]))


def test_a_macos_15_host_has_a_faiss_wheel():
    with _host(("cp312", "cp312", "macosx_15_0_arm64"), ("cp310", "abi3", "macosx_15_0_arm64")):
        require_pinned_wheel_for_host("faiss-cpu")


def test_a_macos_14_host_is_told_faiss_has_no_wheel_for_it():
    with _host(("cp312", "cp312", "macosx_14_0_arm64"), ("cp310", "abi3", "macosx_14_0_arm64")):
        with pytest.raises(NoPinnedWheel) as caught:
            require_pinned_wheel_for_host("faiss_cpu")

    message = str(caught.value)
    assert f"faiss-cpu {provisioning_wheels.FAISS_VERSION}" in message
    assert "macosx_14_0_arm64" in message
    assert "exact scan" in message


def test_every_pinned_distribution_fits_some_pinned_platform():
    """Each pinned wheel's own tags satisfy the check, so no pinned row is unreachable."""
    from packaging.utils import parse_wheel_filename

    for filename in provisioning_wheels.PINNED_WHEEL_SHA256:
        name, _, _, tags = parse_wheel_filename(filename)
        with _host(*((t.interpreter, t.abi, t.platform) for t in tags)):
            require_pinned_wheel_for_host(str(name))
