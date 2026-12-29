"""Test-only launcher: Kiro Crew's real Slack channel server, with Slack's two addresses
moved to a loopback fake.

    python -P slack_loopback_server.py <fake Web API base>

It runs ``python -m kirocrew_channel_slack`` unchanged in every other respect, with
``CHANNEL_REAL=1`` as the entry sets it: the real-Slack checks, the posture gate, the
Socket Mode feed and the proof secret all run. Two things are replaced, both Slack's
own: the Web API base (``server.REAL_BASE``, read from this launcher's argument, never
from the environment) and, through that API's ``apps.connections.open`` answer, the
Socket Mode websocket the feed connects to. Nothing shipped reads either.
"""

from __future__ import annotations

import runpy
import sys

from kirocrew_channel_slack import server

server.REAL_BASE = sys.argv.pop(1).rstrip("/") + "/"
runpy.run_module("kirocrew_channel_slack", run_name="__main__", alter_sys=True)
