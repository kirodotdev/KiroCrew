"""Steer delivery is a turn-scoped receipt, not a second queued prompt."""
import json
from io import StringIO

import pytest

from kiro_byo.acp.acp_server import AcpServer, Session


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setenv('KIRO_BYO_HOME', str(home))
    monkeypatch.setattr('kiro_byo.acp.acp_server.home_dir', lambda: home)
    stdout = StringIO()
    server = AcpServer(stdin=StringIO(), stdout=stdout)
    session = Session('steer-test', str(tmp_path), 'echo')
    server._persist_session(session)
    server._put_session(session)
    yield server, session, stdout
    server._executor.shutdown(wait=True)


def updates(stdout):
    return [row['params']['update']['_meta']['kiro']
            for row in map(json.loads, stdout.getvalue().splitlines())
            if row.get('method') == 'session/update'
            and 'kiro' in row['params']['update'].get('_meta', {})]


def test_next_turn_reopens_steering_and_success_seals_receipts(runtime, monkeypatch):
    server, session, stdout = runtime
    accepted = []

    def execute(req_id, params, s, *args):
        mid = f'm-{req_id}'
        accepted.append(server._queue_steer(s, f'correction {req_id}', mid))
        if accepted[-1][0]:
            assert server._consume_queued_steers_for_turn(s)
        server._consume_queued_steers_for_turn(s, close_if_empty=True)
        server.result(req_id, {'stopReason': 'end_turn'})

    monkeypatch.setattr(server, '_execute_prompt_request_locked', execute)
    for rid in (1, 2):
        server._handle_prompt_request(rid, {'sessionId': session.session_id})
    assert accepted == [(True, 'queued'), (True, 'queued')]
    assert session.turn_injected_steer_ids == []
    assert [m['content'] for m in session.messages] == ['correction 1', 'correction 2']
    assert [u['messageId'] for u in updates(stdout) if u['kind'] == 'steering_injected'] == ['m-1', 'm-2']
    assert server._queue_steer(session, 'correction 1', 'm-1') == (True, 'duplicate_injected')


def test_unconsumed_steers_released_with_ids_on_terminal(runtime, monkeypatch):
    server, session, stdout = runtime
    def execute(req_id, params, s, *args):
        assert server._queue_steer(s, 'unread', 'pending')[0]
        server.error(req_id, -32603, 'synthetic terminal failure')
    monkeypatch.setattr(server, '_execute_prompt_request_locked', execute)
    server._handle_prompt_request(1, {'sessionId': session.session_id})
    assert not session.steer_queue and not session.steer_pending_ids
    assert session.steer_receipts['pending'][1] == 'cleared'
    assert any(u.get('messageIds') == ['pending'] for u in updates(stdout) if u['kind'] == 'steering_cleared')
    assert not session.steer_accepting


def test_wrapped_steer_echo_preserves_wire_identity(runtime):
    server, session, stdout = runtime
    session.active_turn = True
    wire = '<user_message>\n补充说明\n</user_message>'
    server._handle_session_steer_request(1, {'sessionId': session.session_id, 'messageId': 'wrapped', 'message': wire})
    assert server._consume_queued_steers_for_turn(session)
    assert session.messages[-1]['content'] == '补充说明'
    events = [u for u in updates(stdout) if u.get('messageId') == 'wrapped']
    assert [u['kind'] for u in events] == ['steering_queued', 'steering_injected']
    assert all(u['content'] == wire for u in events)
    assert server._queue_steer(session, wire, 'wrapped') == (True, 'duplicate_injected')
    assert len(session.messages) == 1


def test_successful_previous_steer_not_cleared_by_next_cancel(runtime, monkeypatch):
    server, session, stdout = runtime
    def execute(req_id, params, s, *args):
        if req_id == 1:
            assert server._queue_steer(s, 'first', 'one')[0]
            assert server._consume_queued_steers_for_turn(s)
            server.result(req_id, {'stopReason': 'end_turn'})
        else:
            server._rollback_turn_injected_steers(s)
            server.result(req_id, {'stopReason': 'cancelled'})
    monkeypatch.setattr(server, '_execute_prompt_request_locked', execute)
    for rid in (1, 2):
        server._handle_prompt_request(rid, {'sessionId': session.session_id})
    assert session.steer_receipts['one'][1] == 'injected'
    assert not any(u['kind'] == 'steering_cleared' for u in updates(stdout))


def _rpc(server, session, method, rid, **params):
    server.handle({'jsonrpc': '2.0', 'id': rid, 'method': method,
                   'params': {'sessionId': session.session_id, **params}})


def frames(stdout):
    return list(map(json.loads, stdout.getvalue().splitlines()))


def wire_updates(stdout):
    return [f['params']['update'] for f in frames(stdout)
            if f.get('method') == 'session/update']


def test_clear_unread_and_resend_siblings_without_closing_turn(runtime):
    server, session, out = runtime
    session.active_turn = True
    for rid, mid, text in [(1, 'one', 'remove'), (2, 'two', 'keep')]:
        _rpc(server, session, '_session/steer', rid, messageId=mid, message=text)
    _rpc(server, session, '_session/steer/clear', 3)
    data = frames(out)
    idx = next(i for i, f in enumerate(data) if f.get('id') == 3)
    assert data[idx]['result'] == {'cleared': True}
    drop = data[idx+1]['params']['update']
    assert drop['sessionUpdate'] == 'AgentExecutionUserMessageCleared'
    assert drop['_meta']['kiro']['messageIds'] == ['one', 'two']
    assert session.active_turn and session.steer_accepting
    assert not session.steer_event.is_set() and not session.steer_queue
    # Crew resends the unaffected sibling as a new request, without an id.
    _rpc(server, session, '_session/steer', 4, message='keep')
    assert server._consume_queued_steers_for_turn(session)
    assert [m['content'] for m in session.messages] == ['keep']
    assert [u['content'] for u in wire_updates(out)
            if u['sessionUpdate'] == 'steering_consumed'] == ['keep']
    assert server._queue_steer(session, 'remove', 'one') == (False, 'duplicate_cleared')


def test_clear_already_consumed_or_empty_never_claims_drop(runtime):
    server, session, out = runtime
    session.active_turn = True
    _rpc(server, session, '_session/steer', 1, message='read', messageId='read')
    assert server._consume_queued_steers_for_turn(session)
    _rpc(server, session, '_session/steer/clear', 2)
    assert frames(out)[-1]['result'] == {'cleared': True}
    assert not any(u['sessionUpdate'] == 'AgentExecutionUserMessageCleared' for u in wire_updates(out))
    assert session.steer_receipts['read'][1] == 'injected'
    assert session.messages[-1]['content'] == 'read'


def test_clear_then_provider_interrupt_continues_original_task(runtime):
    from kiro_byo.providers import ProviderInterrupted
    server, session, out = runtime
    session.active_turn = True
    assert server._queue_steer(session, 'remove', 'one')[0]
    _rpc(server, session, '_session/steer/clear', 2)
    assert server._handle_provider_interruption(session, history_start=0,
            interruption=ProviderInterrupted('unfinished')) == 'continue'
    assert not session.steer_restart_pending
    assert session.messages[-1]['content'] == 'unfinished'
    assert not any(m['role'] == 'user' for m in session.messages)


def test_origin_automation_keeps_wire_echo_and_distinct_host_context(runtime):
    server, session, out = runtime
    session.active_turn = True
    wire = '<user_message>\nworkflow wake\n</user_message>'
    _rpc(server, session, '_session/steer', 1, message=wire, origin='automation')
    assert server._consume_queued_steers_for_turn(session)
    assert session.messages[-1]['content'] == '[LIVE STEERING - New message from host application]\nworkflow wake'
    assert [u['content'] for u in wire_updates(out)
            if u['sessionUpdate'] == 'steering_consumed'] == [wire]


def test_terminal_release_not_explicit_retract(runtime):
    server, session, out = runtime
    session.active_turn = True
    _rpc(server, session, '_session/steer', 1, message='pending')
    server._clear_steers(session)
    assert wire_updates(out)[-1]['sessionUpdate'] == 'steering_cleared'
    assert not session.steer_accepting


def test_clear_does_not_overtake_durable_consumption(runtime, monkeypatch):
    import threading
    server, session, out = runtime
    session.active_turn = True
    assert server._queue_steer(session, 'read', 'one')[0]
    entered, proceed, clear_started = threading.Event(), threading.Event(), threading.Event()
    persist = server._persist_session
    failures = []

    def blocked(s):
        entered.set()
        assert proceed.wait(3)
        return persist(s)

    def consume():
        try:
            assert server._consume_queued_steers_for_turn(session)
        except BaseException as exc:
            failures.append(exc)

    def clear():
        try:
            clear_started.set()
            _rpc(server, session, '_session/steer/clear', 2)
        except BaseException as exc:
            failures.append(exc)

    monkeypatch.setattr(server, '_persist_session', blocked)
    a = threading.Thread(target=consume)
    b = threading.Thread(target=clear)
    a.start()
    try:
        assert entered.wait(3)
        b.start()
        assert clear_started.wait(3)
    finally:
        proceed.set()
        a.join(5)
        b.join(5)
    assert not failures and not a.is_alive() and not b.is_alive()
    assert [u['sessionUpdate'] for u in wire_updates(out)] == ['steering_queued', 'steering_consumed']
    assert frames(out)[-1]['result'] == {'cleared': True}


def test_rc4_native_classification_settlement_and_upgrade(runtime):
    """Use exact Crew archive source, isolating only pure routines from dependencies."""
    import ast
    import os
    import re
    import zipfile
    from pathlib import Path
    from types import SimpleNamespace
    from kiro_byo.host import crew_current_patch as patch
    from kiro_byo.host import crew_patch_common as common

    path = Path(os.environ.get('KIRO_CREW_SOURCE_ZIP', '/mnt/data/kiro_crew.zip'))
    if not path.is_file():
        pytest.skip('Crew source archive unavailable')
    with zipfile.ZipFile(path) as z:
        def source(name):
            return z.read('kiro_crew/' + name).decode('utf-8-sig').replace('\r\n', '\n')
        def load_function(name, function, ns):
            tree = ast.parse(source(name))
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function)
            # Postponed annotations avoid importing unrelated runtime classes.
            module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), node], type_ignores=[])
            exec(compile(ast.fix_missing_locations(module), name, 'exec'), ns)
            return ns[function]
        classify = load_function('acp/_dispatch.py', 'classify_notification', {
            'METHOD_REQUEST_PERMISSION': 'session/request_permission', 'METHOD_SESSION_UPDATE': 'session/update',
            'METHOD_KIRO_SESSION_UPDATE': '_kiro.dev/session/update',
        })
        # Use Crew's original equality/count-aware settlement logic, with
        # identity redaction for benign fixture text (not a redaction test).
        scope = {'re': re, 'redact_text': lambda x: x, 'escape_user_message_markup': lambda x: x,
                 '_BLOCK_RE': re.compile(r'<user_message>\n(.*?)\n</user_message>', re.DOTALL)}
        load_function('dashboard/steer_settle.py', '_settlement_key', scope)
        settle = load_function('dashboard/steer_settle.py', 'settle_consumed_steers', scope)
        rel = 'src/kiro_crew/agent_sdk/backends_turns.py'
        raw = source('agent_sdk/backends_turns.py')
        # The supplied host can be pristine or already BYO-patched. Recreate
        # the earlier fixed point by reversing only the exact owned membership,
        # not by assuming an already-installed host was pristine.
        old = raw
        if patch.inspect(rel, raw).state == 'patched':
            current = 'ACP_BACKENDS_STEER_RETRACT = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_KIRO_BYO})'
            previous = 'ACP_BACKENDS_STEER_RETRACT = frozenset({ACP_BACKEND_KIRO})'
            assert raw.count(current) == 1, 'Unexpected retract declaration in supplied host'
            old = raw.replace(current, previous, 1)
        old = common._add_import_name(old, 'kiro_crew.agent_sdk.backends', 'ACP_BACKEND_KIRO_BYO')
        for cap in ('ACP_BACKENDS_STEER', 'ACP_BACKENDS_COMPACT', 'ACP_BACKENDS_INLINE_COMPACTION'):
            old = common._add_collection_expr(old, cap, 'ACP_BACKEND_KIRO_BYO')
        assert patch.inspect(rel, old).state == 'upgradeable'
        new = patch.patch_text(rel, raw)
        assert patch.patch_text(rel, old) == new == patch.patch_text(rel, new)
        compile(new, rel, 'exec')
        assert 'ACP_BACKEND_KIRO_BYO' in next(line for line in new.splitlines() if line.startswith('ACP_BACKENDS_STEER_RETRACT ='))

    server, session, out = runtime
    session.active_turn = True
    _rpc(server, session, '_session/steer', 1, message='<user_message>\nread\n</user_message>')
    assert server._consume_queued_steers_for_turn(session)
    _rpc(server, session, '_session/steer', 2, message='drop')
    _rpc(server, session, '_session/steer/clear', 3)
    for f in frames(out):
        if f.get('method') == 'session/update':
            msg = SimpleNamespace(params=f['params'], is_method=lambda method: method == f['method'])
            assert classify(msg) == 'steer'
    consumed = next(u for u in wire_updates(out) if u['sessionUpdate'] == 'steering_consumed')
    assert settle(['read', 'drop'], consumed['content']) == ['drop']
