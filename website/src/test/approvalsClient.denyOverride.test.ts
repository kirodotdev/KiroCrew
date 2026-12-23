import { describe, expect, it } from 'vitest'
import { coordinatorDenyOverrideMeta, decideApprovalPath } from '../api/client/approvals'
import type { ApprovalTarget } from '../types'

describe('coordinatorDenyOverrideMeta', () => {
  it('carries the override fields of a record that names a rule', () => {
    expect(coordinatorDenyOverrideMeta({
      deny_override_rule: 'local-destructive-chmod-777',
      deny_override_reason: 'denied',
      deny_override_family: 'shell',
      deny_override_detail: 7,
      deny_override_command: 'chmod 777 x',
    })).toEqual({
      deny_override_rule: 'local-destructive-chmod-777',
      deny_override_reason: 'denied',
      deny_override_family: 'shell',
      deny_override_command: 'chmod 777 x',
    })
  })

  it('carries which one answer the server takes', () => {
    expect(coordinatorDenyOverrideMeta({ deny_override_rule: 'r', deny_override_session_only: '1' })).toEqual({ deny_override_rule: 'r', deny_override_session_only: '1' })
    expect(coordinatorDenyOverrideMeta({ deny_override_rule: 'r', deny_override_once_only: '1' })).toEqual({ deny_override_rule: 'r', deny_override_once_only: '1' })
  })

  it('is empty for a record with no rule', () => {
    expect(coordinatorDenyOverrideMeta({})).toEqual({})
    expect(coordinatorDenyOverrideMeta({ deny_override_rule: '', deny_override_reason: 'x' })).toEqual({})
    expect(coordinatorDenyOverrideMeta({ deny_override_rule: 3 })).toEqual({})
  })
})

describe('decideApprovalPath', () => {
  it('sends an override action to the coordinator decide route', () => {
    const target = { origin: 'coordinator', id: 'a/1', slot: 's', instance: 'i' } as ApprovalTarget
    expect(decideApprovalPath(target, 'deny_override_session')).toBe('/api/approvals/a%2F1/deny_override_session')
  })
})
