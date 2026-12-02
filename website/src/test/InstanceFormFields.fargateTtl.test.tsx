/**
 * A Fargate crew has no token, so its form hides the Token TTL field. A TTL left
 * invalid on another transport must not hold Save disabled behind a field the
 * user cannot see, and must not be sent to a backend that would refuse it.
 */
import { describe, expect, it } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { InstanceView } from '../api/client/instances'
import {
  EMPTY_INSTANCE_FORM,
  instanceFormFromView,
  useInstanceFormState,
} from '../pages/settings/InstanceFormFields'

const TARGET = 'ecs:my-cluster_taskid_runtimeid'

function fargateForm(ttl: string) {
  const hook = renderHook(() => useInstanceFormState(EMPTY_INSTANCE_FORM))
  act(() => {
    hook.result.current.set('name', 'task')
    hook.result.current.set('ttl', ttl)
    hook.result.current.set('method', 'fargate')
    hook.result.current.set('ssmTarget', TARGET)
  })
  return hook.result.current
}

const STORED_FARGATE: InstanceView = {
  id: 'task-1',
  name: 'task',
  ssh_host: '',
  remote_port: 8080,
  local_port: 0,
  ttl: '1d',
  remote_bin: '',
  connection_method: 'fargate',
  ssm_target: TARGET,
  aws_profile: '',
  aws_region: '',
  ssm_run_as: '',
  was_connected: false,
  status: { instance_id: 'task-1', state: 'disconnected' },
}

describe('Fargate form and the hidden Token TTL', () => {
  it('can be saved when the TTL left over from another transport is invalid', () => {
    const form = fargateForm('1d')
    expect(form.valid).toBe(true)
  })

  it('omits an invalid TTL from the request instead of sending one the backend refuses', () => {
    const body = fargateForm('1d').body()
    expect(body).not.toHaveProperty('ttl')
  })

  it('can save an edit of a stored Fargate crew whose ttl is not <n>h or <n>m', () => {
    const initial = instanceFormFromView(STORED_FARGATE)
    const hook = renderHook(() => useInstanceFormState(initial))
    expect(hook.result.current.valid).toBe(true)
    expect(hook.result.current.patch(STORED_FARGATE)).not.toHaveProperty('ttl')
  })

  it('still sends a valid TTL unchanged', () => {
    expect(fargateForm('3h').body()).toMatchObject({ ttl: '3h' })
  })

  it('still refuses an invalid TTL on a transport that shows the field', () => {
    const hook = renderHook(() => useInstanceFormState(EMPTY_INSTANCE_FORM))
    act(() => {
      hook.result.current.set('name', 'box')
      hook.result.current.set('sshHost', 'box.example')
      hook.result.current.set('ttl', '1d')
    })
    expect(hook.result.current.valid).toBe(false)
  })
})
