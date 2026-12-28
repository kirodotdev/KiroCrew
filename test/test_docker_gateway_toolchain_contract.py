"""The gateway image carries the shell tools the read-only command list runs.

``security/readonly_bash.py`` runs ``diff``, ``hostname`` and ``which`` without
asking. The Debian slim base carried all three; the Amazon Linux 2023 base
carries none of them, so a ``dnf install`` operand dropped from
``docker/Dockerfile`` leaves the image building, booting and passing every
other gate while an agent's ``which`` gets ``command not found``.

AL2023's ``which`` package also installs ``/etc/profile.d/which2.sh`` (and its
csh twin), which exports ``which`` as a shell function into every login and
interactive shell. A gateway started from such a shell inherits
``BASH_FUNC_which%%`` and ``name_grant`` refuses every name-based approval for
its whole run, so the recipe removes both files in the layer that installs the
package.

Static and offline: it reads only the Dockerfile text, through the same
instruction reader and ``dnf install`` operand reader the crew image's
toolchain contract uses.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_crew_image_toolchain_contract import _dnf_install_operands, _final_stage_instructions

from kiro_crew.security.readonly_bash import _READ_ONLY_BASH_PREFIXES

ROOT = Path(__file__).resolve().parents[1]

GATEWAY_DOCKERFILE = ROOT / "docker" / "Dockerfile"

#: ``dnf package -> the read-only verb it provides``, for every read-only verb
#: the AL2023 base does not carry and the Debian slim base did.
READ_ONLY_VERB_PACKAGES: dict[str, str] = {
    "diffutils": "diff",
    "hostname": "hostname",
    "which": "which",
}

WHICH_PROFILE_SCRIPTS = ("/etc/profile.d/which2.sh", "/etc/profile.d/which2.csh")


@pytest.mark.parametrize(
    ("package", "verb"),
    sorted(READ_ONLY_VERB_PACKAGES.items()),
    ids=sorted(READ_ONLY_VERB_PACKAGES),
)
def test_the_gateway_installs_each_read_only_verb_the_base_lacks(package: str, verb: str) -> None:
    assert verb in _READ_ONLY_BASH_PREFIXES, (
        f"{verb} left the read-only command list, so {package} needs another reason "
        "to be in the gateway image"
    )
    installed = _dnf_install_operands(_final_stage_instructions(GATEWAY_DOCKERFILE))
    assert package in installed, (
        f"docker/Dockerfile no longer installs {package}: the read-only command list "
        f"runs {verb} without asking, and an agent shell gets `command not found`"
    )


def _removed_after_install(inst: str) -> set[str]:
    """Paths an ``rm`` command removes after this instruction's ``dnf install``."""
    tail = inst.split("dnf install", 1)[1]
    removed: set[str] = set()
    for command in re.split(r"&&|;", tail)[1:]:
        words = command.split()
        if words[:1] == ["rm"]:
            removed.update(w for w in words[1:] if not w.startswith("-"))
    return removed


def test_the_which_profile_scripts_leave_with_the_layer_that_installs_which() -> None:
    installs = [
        inst
        for inst in _final_stage_instructions(GATEWAY_DOCKERFILE)
        if "which" in _dnf_install_operands([inst])
    ]
    assert installs, "no layer installs which"
    for install in installs:
        kept = set(WHICH_PROFILE_SCRIPTS) - _removed_after_install(install)
        assert not kept, (
            f"a layer that installs which keeps {sorted(kept)}, which export `which` as "
            "a shell function and make a gateway started from that shell refuse every "
            "name-based approval"
        )
