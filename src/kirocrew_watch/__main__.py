"""``python -m kirocrew_watch``: run the ``kirocrew-watch`` MCP server on stdio.

It reads the data home the usual way (``KIROCREW_HOME``, else ``~/.kiro/crew``) for
``dashboard.gitlab_hosts`` and the monitor settings its providers read. It exits
when its client closes stdin. The MCP gateway daemon starts it for a chat's event
subscription (``mcp_gateway.owned_targets``); one process serves every chat.
"""

from __future__ import annotations

from kirocrew_watch.providers import ProviderProbe, github_retry_at, gitlab_hosts
from kirocrew_watch.server import create_server
from kirocrew_watch.watch import Watch


def main() -> None:
    watch = Watch(ProviderProbe(), gitlab_hosts=gitlab_hosts, retry_at=github_retry_at)
    create_server(watch).run("stdio")


if __name__ == "__main__":
    main()
