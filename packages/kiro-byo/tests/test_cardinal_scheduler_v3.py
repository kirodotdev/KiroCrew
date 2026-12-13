"""V3: a safe retry cannot consume the last first-attempt opportunity of a peer."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentRuntime, AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.providers.base import ChatTurn, ProviderTransportError, ToolCall
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, MAX_PROVIDER_ROUNDS
from kiro_byo.runtime.turn_state import TurnPhase


@pytest.mark.parametrize('remaining,scenario,expected', [
    (3, 'retry', ['a', 'b']),
    (4, 'retry', ['a', 'a', 'b']),
    (3, 'tool_continuation', ['a', 'a']),
    (3, 'required_worker', ['a', 'a']),
    (3, 'cancel_peer', ['a', 'a']),
    (3, 'normal', ['a', 'b']),
])
def test_live_batch_first_attempt_priority(remaining, scenario, expected, tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    models = tuple(ModelSpec(provider_id='p', provider_name='p', model_id=m, name=m) for m in ('a','b'))
    provider = ProviderSpec(id='p', name='p', type='openai-compatible', base_url='https://p.invalid/v1', api_key='', models=models)
    session = Session('s', '.', 'fixture')
    server = AcpServer()
    # Use the real single-slot executor to freeze first-arrival order.
    session._kiro_agent_runtime = AgentRuntime(session.agent_registry, max_workers=1)
    state = _ProviderLoopState(provider, models[0], [], (provider, models[0], ''), '', '', '', '')
    state.turn_state.phase = TurnPhase.CONTINUE
    state.relay_next_role = 'worker'
    state.provider_rounds_total = MAX_PROVIDER_ROUNDS - remaining
    plan = ExecutionPlan(None, 'fixture', None, (), TaskProfile(*(0.5,)*9), (
        AgentSpec('lead', 'lead', required=True),
        AgentSpec('worker', 'gather a', name='a', tool_policy='read_only'),
        AgentSpec('worker', 'gather b', name='b', tool_policy='read_only', required=scenario=='required_worker'),
    ), max_agents=3, max_parallel=1)
    calls=[]
    def invoke(p, model_id, *args, **kwargs):
        calls.append(model_id)
        if len(calls)==1:
            if scenario == 'cancel_peer':
                peer=session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')[1]
                peer.cancel_event.set()
            if scenario in ('retry','required_worker','cancel_peer'):
                raise ProviderTransportError('fixture')
            if scenario=='tool_continuation':
                return ChatTurn('', (ToolCall('x','not_offered','{}'),))
        return ChatTurn('findings')
    try:
        with patch.object(server, '_project_agent_state'), patch.object(server,'_runtime_event') as trace, patch.object(server,'_active_tools_for_turn',return_value=[]), patch.object(CardinalSystem,'route_workers',return_value=tuple(SimpleNamespace(provider=provider,model=m) for m in models)), patch.object(server,'_subagent_chat_completion_turn',side_effect=invoke), patch('kiro_byo.cardinal.recovery_policy.RecoveryPolicy.wait_to_retry',return_value=True), patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan=server._begin_agent_plan(session,plan)
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=object(),routing_decision=SimpleNamespace(use_runtime_evidence=False),reasoning_profile=None,routing_signals=None,runtime_mode_context='')
        assert calls==expected
        assert state.provider_rounds_total==MAX_PROVIDER_ROUNDS-remaining+len(expected)
        receipts=[c.kwargs['data'] for c in trace.call_args_list if c.args[0]=='cardinal.scheduler.retry']
        assert len(receipts)==int(scenario=='retry' and remaining==3)
        if receipts:
            assert receipts[0]['reason_code']=='peer_initial_slot_reserved'
            assert receipts[0]['execution_disposition']=='not_dispatched'
            assert receipts[0]['budget_before']==receipts[0]['budget_after']==2
            tasks=session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')
            assert [t.status for t in tasks]==['failed','completed']
        assert state.relay is None and state.relay_next_role=='lead'
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()


def _batch(remaining, *, required_review=False, count=3):
    from kiro_byo.cardinal.cardinal_budget import OptionalWorkerBatchAdmission
    from kiro_byo.runtime.turn_state import TurnState
    session = Session('s', '.', 'fixture')
    state = SimpleNamespace(turn_state=TurnState())
    for _ in range(MAX_PROVIDER_ROUNDS-remaining):
        state.turn_state.note_provider_round()
    _, tasks = session.agent_registry.begin_plan('s', tuple(
        AgentSpec('worker', 'gather', name=f'w{i}', tool_policy='read_only') for i in range(count)))
    return session, state, tasks, OptionalWorkerBatchAdmission(session,state,tasks,required_review=required_review)


@pytest.mark.parametrize('review', [False, True])
def test_atomic_peer_first_attempt_and_review_reserve(review):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    protected=1+int(review)
    session,state,tasks,batch=_batch(protected+3,required_review=review)
    assert batch.admit(tasks[0],'initial')[0]
    # Two fresh peers remain, and two optional attempts remain. Race retry vs
    # both initials repeatedly; whether either peer wins, the last free slot
    # stays protected until its own initial. There is never a second counter.
    gate=Barrier(3)
    def enter(pair):
        task,phase=pair
        gate.wait(timeout=5)
        return batch.admit(task,phase)
    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes=list(pool.map(enter, [(tasks[0],'safe_retry'),(tasks[1],'initial'),(tasks[2],'initial')]))
    assert not outcomes[0][0]
    assert all(row[0] for row in outcomes[1:])
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-protected
    assert sum(CardinalSystem.reserve_provider_round(session,state) for _ in range(protected+1))==protected


@pytest.mark.parametrize('withdrawal',['cancel','finish','resume','continuation','terminal'])
def test_unavailable_peer_does_not_protect_phantom_slot(withdrawal):
    _,state,tasks,batch=_batch(3,count=2)
    assert batch.admit(tasks[0],'initial')[0]
    peer=tasks[1]
    if withdrawal=='cancel': peer.cancel_event.set()
    elif withdrawal=='finish': batch.finish(peer)
    elif withdrawal=='resume': peer.generation=1
    elif withdrawal=='continuation': peer.continuation_count=1
    else: peer.status='failed'
    assert batch.admit(tasks[0],'safe_retry')[0]
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-1


@pytest.mark.parametrize('veto',['crew','parent_cancel','task_cancel'])
def test_batch_never_grants_dispatch_after_control_veto(veto):
    session,state,tasks,batch=_batch(8)
    if veto=='crew': session.crew_graph_owned_seen=True
    elif veto=='parent_cancel': session.cancel_event.set()
    else: tasks[0].cancel_event.set()
    assert batch.admit(tasks[0],'initial')==(False,'',None)
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-8


def test_v3_only_limits_pristine_retry_not_existing_continuation_or_resume():
    for phase,resumed in [('continuation',False),('safe_retry',True)]:
        _,state,tasks,batch=_batch(3,count=2)
        assert batch.admit(tasks[0],'initial')[0]
        if resumed: tasks[0].generation=1
        assert batch.admit(tasks[0],phase)[0]
        assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-1


def test_v3_vectors_and_all_small_budget_states():
    from dataclasses import asdict
    import hashlib,json
    from pathlib import Path
    from kiro_byo.cardinal.cardinal_scheduler import WorkerRetryRequestV3, PythonWorkerRetryScheduler, worker_retry_refusal, observed_retry_refusal
    rows=json.loads((Path(__file__).parent/'fixtures/cardinal_scheduler_retry_v3.json').read_text())['vectors']
    for row in rows:
        req=WorkerRetryRequestV3.from_json(row['canonical_request'].encode('ascii'))
        dec=PythonWorkerRetryScheduler().propose(req)
        assert asdict(dec)==row['decision']
        assert req.canonical_bytes().decode('ascii')==row['canonical_request']
        payload=json.dumps({'request':asdict(req),'decision':asdict(dec)},sort_keys=True,separators=(',',':')).encode('ascii')
        assert hashlib.sha256(payload).hexdigest()==row['sha256']
        receipt=worker_retry_refusal(req)
        assert observed_retry_refusal(receipt)==(dec.action=='reduce_optional_work')
        if receipt: assert not observed_retry_refusal({**receipt,'pending_initial':True})
    for remaining in range(65):
        for peers in range(9):
            for review in (False,True):
                req=WorkerRetryRequestV3(3,64-remaining,remaining,review,peers)
                v3=PythonWorkerRetryScheduler().propose(req)
                assert (v3.action=='reduce_optional_work')==(1+int(review)<remaining<=1+int(review)+peers)


@pytest.mark.parametrize('payload',[
    b'{"schema_version":3,"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":1}',
    b'{"schema_version":4,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":1}',
    b'{"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":NaN}',
    b'{"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":true}',
    b'{"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":65}',
    b'{"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":-1}',
    b'{"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":0,"pending_initial":1}',
    b'{"schema_version":3,"generation":2147483647,"remaining_rounds":2,"required_review":false,"pending_initial":1}',
    b'{"schema_version":3,"generation":0,"remaining_rounds":2,"required_review":false,"pending_initial":1,"prompt":"x"}',
    b' '*513,
])
def test_v3_strict_wire_rejects(payload):
    from kiro_byo.cardinal.cardinal_scheduler import WorkerRetryRequestV3
    with pytest.raises(ValueError): WorkerRetryRequestV3.from_json(payload)




@pytest.mark.parametrize('mode',['persistent','unknown','temporary','incognito'])
def test_v3_receipt_uses_existing_privacy_gate(mode,tmp_path,monkeypatch):
    from kiro_byo.cardinal.cardinal_scheduler import WorkerRetryRequestV3,worker_retry_refusal
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','metadata')
    session=Session('s','.','fixture',host_options=CrewSessionOptions(memory_mode=mode,crew_managed=True,confirmed=True))
    server=AcpServer()
    server.runtime_trace=RuntimeTraceStore(path=tmp_path/'trace.jsonl')
    try:
        server._runtime_event('cardinal.scheduler.retry',session,data=worker_retry_refusal(WorkerRetryRequestV3(3,62,2,False,1)))
        assert len(server.runtime_trace.recent(10))==int(mode=='persistent')
    finally:
        server._executor.shutdown()


@pytest.mark.parametrize('peer_refusal', [False, True])
def test_refusal_serializes_frozen_snapshot_outside_budget_lock(peer_refusal, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from kiro_byo.cardinal import cardinal_scheduler as scheduler

    session, state, tasks, batch = _batch(3 if peer_refusal else 1, count=2)
    if peer_refusal:
        assert batch.admit(tasks[0], 'initial')[0]
    original = scheduler._canonical
    before = state.turn_state.provider_rounds
    with ThreadPoolExecutor(max_workers=1) as pool:
        def encode(value):
            # A different caller can commit while this rejected receipt is encoded.
            future = pool.submit(CardinalSystem.reserve_provider_round, session, state)
            assert future.result(timeout=1), 'receipt holds the shared budget lock'
            return original(value)
        monkeypatch.setattr(scheduler, '_canonical', encode)
        accepted, event, receipt = batch.admit(tasks[0], 'safe_retry' if peer_refusal else 'initial')
    monkeypatch.setattr(scheduler, '_canonical', original)
    assert not accepted
    assert receipt['generation'] == before
    assert receipt['budget_before'] == receipt['budget_after'] == MAX_PROVIDER_ROUNDS - before
    assert state.turn_state.provider_rounds == before + 1
    if peer_refusal:
        assert event == 'cardinal.scheduler.retry'
        assert scheduler.observed_retry_refusal(receipt)
    else:
        assert event == 'cardinal.scheduler.admission'
        assert scheduler.observed_refusal_reason(receipt)


def test_retry_snapshot_does_not_construct_another_request(monkeypatch):
    from kiro_byo.cardinal.cardinal_scheduler import ScheduleRequestV1, WorkerRetryRequestV3
    def unexpected(*args, **kwargs):
        raise AssertionError('nested request allocation')
    monkeypatch.setattr(ScheduleRequestV1, '__post_init__', unexpected)
    assert WorkerRetryRequestV3(3, 0, 3, False, 1).remaining_rounds == 3
    with pytest.raises(ValueError):
        WorkerRetryRequestV3(3, 2**31 - 1, 1, False, 1)


@pytest.mark.parametrize('scenario,remaining,review,expected', [
    ('progress', 4, False, ['a','b','b']),
    ('progress', 5, True, ['a','b','b']),
    ('progress', 5, False, ['a','b','a','b']),
    ('unoffered', 4, False, ['a','b','a']),
    ('steered', 4, False, ['a','b','a']),
    ('cancelled_peer', 4, False, ['a','b','a']),
])
def test_completed_tool_bundle_precedes_pristine_retry(scenario, remaining, review, expected, tmp_path, monkeypatch):
    """Real batch/registry/admission, controlled interleaving, fake Provider and tool result."""
    from threading import Event
    from unittest.mock import Mock
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    models=tuple(ModelSpec(provider_id='p',provider_name='p',model_id=m,name=m,tool_use=True) for m in ('a','b'))
    provider=ProviderSpec(id='p',name='p',type='openai-compatible',base_url='https://p.invalid/v1',api_key='',models=models)
    session=Session('s','.','fixture'); server=AcpServer()
    session.native=Mock(); session.native.has_tool.return_value=True; session.native.capability_for.return_value="fs_read"
    session._kiro_agent_runtime=AgentRuntime(session.agent_registry,max_workers=2)
    state=_ProviderLoopState(provider,models[0],[],(provider,models[0],''),'','','','')
    state.turn_state.phase=TurnPhase.CONTINUE; state.relay_next_role='worker'
    state.provider_rounds_total=MAX_PROVIDER_ROUNDS-remaining
    specs=(AgentSpec('lead','lead',required=True),AgentSpec('worker','gather a',name='a',tool_policy='read_only'),AgentSpec('worker','gather b',name='b',tool_policy='read_only',max_turns=2))
    plan=ExecutionPlan(None,'fixture',None,(),TaskProfile(*(0.5,)*9),specs,max_agents=3,max_parallel=2)
    a_started=Event(); b_ready=Event(); a_decided=Event()
    calls=[]; tool_results=[]; progress=[]
    catalogue=[{'type':'function','function':{'name':'read','parameters':{}}}]
    def tools(child):
        if any(row.get('role')=='tool' for row in child.messages):
            b_ready.set()
            assert a_decided.wait(5), 'retry did not settle'
        return catalogue
    def invoke(p,model_id,*args,**kwargs):
        if model_id=='a' and not a_started.is_set():
            calls.append('a'); a_started.set()
            raise ProviderTransportError('fixture')
        if model_id=='b' and 'b' not in calls:
            assert a_started.wait(5)
            calls.append('b')
            return ChatTurn('',(ToolCall('read1','unoffered' if scenario=='unoffered' else 'read','{}'),))
        calls.append(model_id)
        if model_id=='a': a_decided.set()
        return ChatTurn('findings '+model_id)
    def wait(*args):
        assert b_ready.wait(5), 'peer did not reach continuation boundary'
        if scenario=='cancelled_peer':
            session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')[1].cancel_event.set()
        return True
    def tool(*args):
        tool_results.append(1)
        return 'fixture read response',0.1,'steered' if scenario=='steered' else ''
    def trace(event,*args,**kwargs):
        if event=='cardinal.scheduler.progress':
            progress.append(kwargs['data']); a_decided.set()
    factory=CardinalSystem.optional_worker_batch_admission
    try:
        with patch.object(server,'_project_agent_state'),patch.object(server,'_runtime_event',side_effect=trace),patch.object(server,'_active_tools_for_turn',side_effect=tools),patch.object(server,'_relay_gathering_tool',return_value=True),patch.object(server,'_execute_native_tool',side_effect=tool),patch.object(CardinalSystem,'route_workers',return_value=tuple(SimpleNamespace(provider=provider,model=m) for m in models)),patch.object(CardinalSystem,'optional_worker_batch_admission',side_effect=lambda s,st,tasks,required_review:factory(s,st,tasks,required_review=required_review or review)),patch.object(server,'_subagent_chat_completion_turn',side_effect=invoke),patch('kiro_byo.cardinal.recovery_policy.RecoveryPolicy.wait_to_retry',side_effect=wait),patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan=server._begin_agent_plan(session,plan)
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=object(),routing_decision=SimpleNamespace(use_runtime_evidence=False),reasoning_profile=None,routing_signals=None,runtime_mode_context='')
        assert calls==expected
        assert len(tool_results)==int(scenario!='unoffered')
        assert state.provider_rounds_total==MAX_PROVIDER_ROUNDS-remaining+len(calls)
        assert state.relay_next_role=='lead'
        assert len(progress)==int(scenario=='progress' and remaining==4+int(review))
        if progress:
            assert progress[0]['reason_code']=='peer_continuation_slot_reserved'
            assert progress[0]['budget_before']==progress[0]['budget_after']==remaining-2
            assert progress[0]['pending_continuation']==1
            assert progress[0]['execution_disposition']=='not_dispatched'
            tasks=session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')
            assert [t.status for t in tasks]==['failed','completed']
            assert 'findings b' in str(session.messages)
    finally:
        a_decided.set(); b_ready.set()
        server._shutdown_agent_runtime(session); server._executor.shutdown()


@pytest.mark.parametrize('withdrawal',['none','cancel','finish','resume','steered','terminal','parent_steer','consumed','foreign','no_initial'])
def test_progress_priority_is_bound_to_one_live_admitted_peer(withdrawal):
    from copy import copy
    session,state,tasks,batch=_batch(5 if withdrawal=='consumed' else 4,count=2)
    a,b=tasks
    assert batch.admit(a,'initial')[0]
    assert batch.admit(b,'initial')[0]
    b.status='running'
    if withdrawal=='foreign':
        batch.note_tool_bundle(copy(b))
    elif withdrawal=='no_initial':
        batch.finish(b)
        batch.note_tool_bundle(b)
    else:
        batch.note_tool_bundle(b)
        batch.note_tool_bundle(b) # same observation cannot reserve another slot
    if withdrawal=='cancel': b.cancel_event.set()
    elif withdrawal=='finish': batch.finish(b)
    elif withdrawal=='resume': b.generation=1
    elif withdrawal=='steered': b.continuation_count=1
    elif withdrawal=='terminal': b.status='completed'
    elif withdrawal=='parent_steer': session.steer_event.set()
    elif withdrawal=='consumed':
        # This fixture begins with an extra round; consuming the marker
        # leaves two rounds, just like the other cases, without rewinding usage.
        assert batch.admit(b,'continuation')[0]
    accepted,event,data=batch.admit(a,'safe_retry')
    assert accepted == (withdrawal!='none')
    if not accepted:
        assert event=='cardinal.scheduler.progress'
        assert data['pending_continuation']==1
        assert data['pending_initial']==0
        assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-2
        assert batch.admit(b,'continuation')[0]
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-1


@pytest.mark.parametrize('review',[False,True])
def test_progress_reserve_does_not_replace_legacy_peer_contract(review):
    protected=1+int(review)
    _,state,tasks,batch=_batch(protected+4,required_review=review)
    a,b,c=tasks
    assert batch.admit(a,'initial')[0]
    assert batch.admit(b,'initial')[0]
    b.status='running'; batch.note_tool_bundle(b)
    ok,event,data=batch.admit(a,'safe_retry')
    assert not ok and event=='cardinal.scheduler.progress'
    assert data['pending_initial']==data['pending_continuation']==1
    assert batch.admit(b,'continuation')[0]
    ok,event,data=batch.admit(a,'safe_retry')
    assert not ok and event=='cardinal.scheduler.retry'
    assert data['pending_initial']==1 and 'pending_continuation' not in data
    assert batch.admit(c,'initial')[0]
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-protected


def test_progress_receipt_is_bounded_separate_and_not_quality_evidence(tmp_path,monkeypatch):
    from kiro_byo.cardinal.cardinal_scheduler import progress_retry_refusal, observed_progress_refusal, observed_retry_refusal
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','metadata')
    receipt=progress_retry_refusal(62,2,False,0,1)
    assert observed_progress_refusal(receipt) and not observed_retry_refusal(receipt)
    store=RuntimeTraceStore(path=tmp_path/'data/runtime_trace/events.jsonl')
    store.record('cardinal.scheduler.progress',data=receipt)
    for field,value in [('budget_after',1),('pending_continuation',True),('pending_continuation',65),('progress_schema_version',2),('scheduler_decision_digest','x'*64),('quality_proof',True)]:
        changed={**receipt,field:value}
        if field=='quality_proof':
            # Extra untrusted keys are not projected, but valid core fields still count.
            assert observed_progress_refusal(changed)
            continue
        assert not observed_progress_refusal(changed)
        store.record('cardinal.scheduler.progress',data=changed)
    for remaining in range(65):
        for initial in range(9):
            for continuation in range(1,9):
                for review in (False,True):
                    got=progress_retry_refusal(64-remaining,remaining,review,initial,continuation)
                    assert bool(got)==(1+int(review)+initial<remaining<=1+int(review)+initial+continuation)
