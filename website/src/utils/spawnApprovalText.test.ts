import { describe, expect, it } from 'vitest'
import { spawnApprovalParts, spawnHoldReason, spawnPromptLabel } from './spawnApprovalText'

describe('spawnApprovalParts', () => {
  it('takes the task whole from a plain prompt and finds no reason', () => {
    expect(spawnApprovalParts('spawn_run(Review the diff (twice))')).toEqual({
      task: 'Review the diff (twice)',
      reason: '',
    })
  })

  it('takes the task exactly when a sentence precedes the prompt', () => {
    const reason = 'A sentence the gateway wrote.'
    const parts = spawnApprovalParts(`${reason} spawn_run(Review the diff (twice))`)
    expect(parts.task).toBe('Review the diff (twice)')
    expect(parts.reason).toBe(reason)
  })

  it('splits at the first marker, so a task that names it keeps it', () => {
    expect(spawnApprovalParts('spawn_run(call spawn_run(x) later)').task).toBe(
      'call spawn_run(x) later',
    )
  })

  it('keeps a task cut before its closing parenthesis', () => {
    expect(spawnApprovalParts('spawn_run(a long task cut off').task).toBe('a long task cut off')
  })

  it('reads text with no marker as the task', () => {
    expect(spawnApprovalParts('')).toEqual({ task: '', reason: '' })
  })
})

describe('spawnHoldReason', () => {
  const reason = 'A sentence the gateway wrote.'

  it('reads the reason of a spawn prompt, past a permission row tag', () => {
    expect(spawnHoldReason('spawn:a1', `${reason} spawn_run(x)`)).toBe(reason)
    expect(spawnHoldReason('spawn:a1', `[subagent] ${reason} spawn_run(x)`)).toBe(reason)
  })

  it('finds none on a plain spawn prompt or any other request', () => {
    expect(spawnHoldReason('spawn:a1', '[subagent] spawn_run(x)')).toBe('')
    expect(spawnHoldReason('tool-1', `${reason} spawn_run(x)`)).toBe('')
    expect(spawnHoldReason(undefined, `${reason} spawn_run(x)`)).toBe('')
  })
})

describe('spawnPromptLabel', () => {
  const reason = 'A sentence the gateway wrote.'

  it('drops the reason and keeps the tag and the task', () => {
    expect(spawnPromptLabel('spawn:a1', `${reason} spawn_run(x)`)).toBe('spawn_run(x)')
    expect(spawnPromptLabel('spawn:a1', `[subagent] ${reason} spawn_run(x)`)).toBe(
      '[subagent] spawn_run(x)',
    )
  })

  it('returns a plain spawn prompt and any other request unchanged', () => {
    expect(spawnPromptLabel('spawn:a1', '[subagent] spawn_run(x)')).toBe('[subagent] spawn_run(x)')
    expect(spawnPromptLabel('tool-1', `${reason} spawn_run(x)`)).toBe(`${reason} spawn_run(x)`)
  })
})
