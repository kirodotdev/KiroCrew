"""Fix14: video observations must correspond to the invoked job/action.

Synthetic metadata only; no provider calls, workspace or user credentials.
"""
import json
import pytest
from kiro_byo.specialist_tool_evidence import specialist_tool_observation

A = 'a' * 64
B = 'b' * 64


def observe(action, payload, **kwargs):
    return specialist_tool_observation('video_task', json.dumps(payload),
                                       arguments={'action': action, **kwargs})['state']


@pytest.mark.parametrize('action,status', [
    ('status', 'completed'), ('status', 'queued'),
    ('reconcile', 'completed'), ('cancel', 'cancelled'),
    ('download', 'completed'),
])
def test_foreign_job_id_never_gets_positive_state(action, status):
    payload = {'local_id': B, 'remote_id': 'remote-b', 'status': status,
               'path': '/workspace/byo-media/v.mp4', 'bytes': 30,
               'job_binding': 'local_job_id', 'integrity_check': 'sha256_verified'}
    assert observe(action, payload, job_id=A) == 'unconfirmed'


def test_missing_local_identity_never_makes_video_status_complete():
    assert observe('status', {'status': 'completed'}, job_id=A) == 'unconfirmed'
    assert observe('submit', {'status': 'queued'}) == 'unconfirmed'
    assert observe('submit', {'status': 'queued', 'duplicate_blocked': True}) == 'unconfirmed'


def test_verified_video_actions_have_correct_identity_and_kind():
    base = {'local_id': A, 'remote_id': 'remote-a'}
    assert observe('submit', {**base, 'status': 'queued'}) == 'submitted_pending'
    assert observe('status', {**base, 'status': 'completed'}, job_id=A) == 'remote_reported_complete'
    assert observe('reconcile', {**base, 'status': 'completed'}, job_id=A, remote_id='remote-a') == 'remote_reported_complete'
    assert observe('cancel', {**base, 'status': 'cancelled'}, job_id=A) == 'remote_reported_cancelled'
    assert observe('status', {**base, 'status': 'completed'}, job_id=A, remote_id='other') == 'unconfirmed'


def test_video_nonexistent_poll_action_does_not_report_execution():
    assert observe('poll', {'local_id': A, 'remote_id': 'remote-a', 'status': 'completed'}, job_id=A) == 'unconfirmed'
