"""Regression: ACP shutdown must not crash when the outbound queue is full."""
from __future__ import annotations

import queue
from io import StringIO
from unittest.mock import Mock

import pytest

from kiro_byo.acp.acp_server import AcpServer


@pytest.mark.parametrize("queue_full", [True, False])
def test_run_shutdown_handles_outbound_queue_full_without_name_error(queue_full):
    server = AcpServer(stdin=StringIO(), stdout=StringIO())
    writer = Mock()
    server._writer_thread = writer

    def mark_writer_started():
        # Simulate a writer stopped behind a saturated stdout. Do not spin up
        # actual threads or depend on the operating system's pipe scheduling.
        server._outbound = queue.Queue(maxsize=1)
        if queue_full:
            server._outbound.put_nowait('queued ACP frame')
        server._writer_started = True

    server._start_outbound_writer = mark_writer_started
    assert server.run() == 0
    writer.join.assert_called_once_with(timeout=10.0)
    if queue_full:
        assert server._outbound.get_nowait() == 'queued ACP frame'
    else:
        assert server._outbound.get_nowait() is None
