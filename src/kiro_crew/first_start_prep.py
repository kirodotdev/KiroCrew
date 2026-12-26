"""Do for a new install what its first gateway start would otherwise wait for.

usage: ``<the new install's python> -I -P -m kiro_crew.first_start_prep``

An update builds the new version beside the running one and switches to it with one
rename (:mod:`kiro_crew.platform.release_apply`), so the new files are new to the system
too. Two things then happen on the first start of that version, one module at a time,
while a person waits:

* macOS checks each compiled library the first time a process maps that very file
  (Gatekeeper with XProtect): about 0.13 s a library, one after another for the whole
  system, for the 45 or so a gateway loads. The answer is kept with the file, and a
  rename of a folder above it changes nothing.
* No boot image exists (:mod:`kiro_crew.boot_image`), so each of about 5,000 modules is
  found, opened and read on its own.

This loads the modules of a gateway start once, which has the libraries checked, and
writes the boot image. The version that is running keeps serving meanwhile. It starts no
gateway and touches no data home: what it imports sees an empty temporary one.

Nothing depends on it. A caller treats a failure as "the first start is slower".
"""

from __future__ import annotations

import importlib
import os
import sys
import tempfile

#: The modules of a gateway start in the order it needs them: up to its page, what reads a
#: saved chat (``gateway_imports.CHATS_MODULE``), and the rest.
GATEWAY_MODULES = (
    "kiro_crew.gateway_entry",
    "kiro_crew.staged_start",
    "kiro_crew.dashboard.first_stage",
    "kiro_crew.gateway_early_start",
    "kiro_crew.gateway_imports",
    "kiro_crew.dashboard.first_stage_chat",
    "kiro_crew.cli_server",
    "kiro_crew.slack.gateway",
    "kiro_crew.dashboard.server",
)
#: The command line, which only an edition's own start loads. Not in the order of the others.
COMMAND_LINE = "kiro_crew.cli"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="kc-first-start-", ignore_cleanup_errors=True) as empty:
        os.environ["KIROCREW_HOME"] = os.path.join(empty, "crew")
        os.environ["KIRO_HOME"] = os.path.join(empty, "kiro")
        # Some modules read the command they belong to while they are imported.
        sys.argv = ["kirocrew", "gateway"]
        from kiro_crew import _bootstrap, boot_image, boot_image_refresh

        _bootstrap.prepare_gateway_imports()
        for name in GATEWAY_MODULES:
            importlib.import_module(name)
        # The order is part of the image: without it the first start of this version loads
        # everything before it answers (:mod:`kiro_crew.staged_start`).
        boot_image.start_is_ready()
        importlib.import_module(COMMAND_LINE)
        # In this process's group, the one a cancelled update kills: a build that outlived
        # it would write into a tree the update is removing.
        boot_image_refresh.refresh(own_group=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
