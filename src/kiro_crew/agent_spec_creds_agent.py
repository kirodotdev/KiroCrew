"""The ``creds-agent`` entry's ``command``, read as the file it starts.

Two writers put a ``creds-agent`` entry in the default agent spec and spell its
``command`` differently: one writes the launcher's bare name, the other the full
path of the same program. The entry flips between the two while nothing the agent
starts has changed. :func:`with_creds_agent_binary` gives both spellings one
value, the real path of the file they name, so a hash taken through it does not
move on the flip.

The rule is narrow on purpose, and it fails toward "no answer":

- only the ``creds-agent`` entry, and only its ``command``: ``args``, ``env`` and
  every other server are left as written;
- only a spelling that names an executable file HERE: a bare name is looked up on
  the search path the agent child gets (this process's ``PATH`` with the
  well-known launcher dirs and the contributed MCP dirs, as ``acp.launch`` builds
  it), an absolute path is taken as it stands, and links are followed. A name that
  finds nothing, a path that names no file, a relative path with a directory part,
  and a name found through a relative ``PATH`` entry or the working directory give
  ``None``;
- only an entry that leaves the search path alone: one whose ``env`` sets its own
  ``PATH`` is started against that path, which this lookup does not read, so it
  gives ``None`` too;
- ``None`` is no document at all, so a caller has nothing to hash and falls back
  to comparing the spec as written.

So two documents hash alike through this only when each one's command named the
same real file at the moment it was read. A ``PATH`` that puts another program
ahead of the launcher makes the bare name a different file, and the hash moves.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

from kiro_crew.env import append_mcp_path_dirs, augmented_path

#: The one entry read this way. Every other server's ``command`` is compared as written.
CREDS_AGENT_SERVER = "creds-agent"


def _binary_of(command: object) -> str | None:
    """The real path of the executable file *command* names, or ``None`` when it names none."""
    if not isinstance(command, str) or not command:
        return None
    if os.path.dirname(command) and not os.path.isabs(command):
        # A relative path with a directory part is resolved against a working
        # directory, and the agent's is not this process's.
        return None
    try:
        # The child's search path, not this process's: a gateway started without
        # the launcher's dir on its PATH (a Dock-launched app) still starts the bare
        # name. Blocking (a ``~user`` entry may expand through a directory service).
        found = shutil.which(
            command, path=append_mcp_path_dirs(augmented_path(os.environ.get("PATH", "")))
        )
        # A relative answer came from a relative PATH entry or, on Windows, from the
        # working directory, which the agent does not share either.
        if not found or not os.path.isabs(found):
            return None
        return os.path.realpath(found)
    except (OSError, ValueError):
        # A name no lookup can take (an embedded NUL on Windows) names no file.
        return None


def _sets_its_own_path(env: object) -> bool:
    """True when an entry's ``env`` names ``PATH``, or is not a mapping this can read."""
    if env is None:
        return False
    if not isinstance(env, dict):
        return True
    # Case-insensitive: a Windows-authored spec says ``Path``.
    return any(str(key).upper() == "PATH" for key in env)


def with_creds_agent_binary(document: dict[str, Any]) -> dict[str, Any] | None:
    """*document* with the ``creds-agent`` command replaced by the file it names.

    ``None`` when *document* has no such entry, the entry sets its own ``PATH``, or
    its command names no executable file: there is then no second reading of the
    spec, only the one as written.
    """
    servers = document.get("mcpServers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get(CREDS_AGENT_SERVER)
    if not isinstance(entry, dict) or _sets_its_own_path(entry.get("env")):
        return None
    binary = _binary_of(entry.get("command"))
    if binary is None:
        return None
    resolved = {**entry, "command": binary}
    return {**document, "mcpServers": {**servers, CREDS_AGENT_SERVER: resolved}}
