"""Fault-injection regressions: session resources must not strand each other."""
from io import StringIO
from unittest.mock import Mock, patch

import pytest

from kiro_byo.acp.acp_server import AcpServer, Session
from kiro_byo.runtime.mcp_client import McpManager, McpError


def test_replacement_retires_old_agent_executor():
    server = AcpServer(stdin=StringIO(), stdout=StringIO())
    old = Session('same', '/tmp', 'old', mcp=Mock(), native=Mock())
    runtime = server._agent_runtime_for_session(old)
    try:
        server._put_session(old)
        new = Session('same', '/tmp', 'new')
        server._put_session(new)
        assert server._get_session('same') is new
        assert server._agent_runtime_for_session(old) is None
        assert not hasattr(old, '_kiro_agent_runtime')
        old.mcp.close.assert_called_once()
        old.native.close.assert_called_once()
    finally:
        runtime.shutdown()
        server._executor.shutdown()


def test_replacement_cleanup_error_does_not_invalidate_published_session():
    server = AcpServer(stdin=StringIO(), stdout=StringIO())
    old = Session('same', '/tmp', 'old', mcp=Mock(), native=Mock())
    old.mcp.close.side_effect = OSError('private details')
    new = Session('same', '/tmp', 'new')
    try:
        server._put_session(old)
        with patch.object(server, 'trace') as trace:
            server._put_session(new)
        assert server._get_session('same') is new
        old.native.close.assert_called_once()
        assert 'private details' not in str(trace.call_args_list)
        assert trace.called
    finally:
        server._executor.shutdown()


def test_retirement_attempts_native_close_even_if_mcp_close_raises():
    server = AcpServer(stdin=StringIO(), stdout=StringIO())
    old = Session('same', '/tmp', 'old', mcp=Mock(), native=Mock())
    old.mcp.close.side_effect = OSError('private details')
    try:
        server._put_session(old)
        server._pop_session('same')
        with pytest.raises(Exception):
            server._quiesce_and_close_runtime(old, timeout=0.01)
        old.native.close.assert_called_once()
        assert 'same' not in server._retiring_sessions
        assert not old.turn_lock.locked()
    finally:
        server._executor.shutdown()


def test_mcp_close_continues_after_one_transport_fails():
    manager = McpManager([], share_catalog=False)
    first, second = Mock(), Mock()
    first.close.side_effect = OSError('private details')
    manager.servers.update(first=first, second=second)
    with pytest.raises(McpError) as error:
        manager.close()
    assert 'private details' not in str(error.value)
    first.close.assert_called_once()
    second.close.assert_called_once()
    assert not manager.servers
    assert manager._closed
    manager.close()
    second.close.assert_called_once()


def test_server_disconnect_cleanup_continues_across_sessions():
    server = AcpServer(stdin=StringIO(), stdout=StringIO())
    first = Session('first', '/tmp', 'old', mcp=Mock(), native=Mock())
    second = Session('second', '/tmp', 'old', mcp=Mock(), native=Mock())
    first.mcp.close.side_effect = OSError('private details')
    server._put_session(first)
    server._put_session(second)
    with patch.object(server, '_persist_session', return_value=True), patch.object(server, '_runtime_event'):
        server.run()
    first.native.close.assert_called_once()
    second.mcp.close.assert_called_once()
    second.native.close.assert_called_once()
    assert not server.sessions
