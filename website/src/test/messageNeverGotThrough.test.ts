/** Retry or Resume under the newest error: Retry only where the agent never had the message. */
import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import { messageNeverGotThrough } from '../pages/chat/transcriptRenderers'

const row = (role: string, content: string, meta?: Record<string, unknown>) => ({ role, content, meta }) as unknown as ChatMessage
const ask = row('user', 'check the notes')
const failed = (notice: string) => row('error', 'x', { notice })
const blocked = failed('organization_blocked')
const replay = row('inject', ask.content, { injectKind: 'user_replay' })
const press = row('inject', '[Continue — requested by the user]\nContinue from where you left off.', { injectKind: 'recovery' })

describe('messageNeverGotThrough', () => {
  it.each(['organization_blocked', 'sign_in_not_renewed', 'signed_in_refused', 'tools_not_ready'])('%s with no work after the message', notice => {
    expect(messageNeverGotThrough([ask, failed(notice)])).toBe(true)
  })

  it.each<[string, ChatMessage[], boolean]>([
    ['a session that did not start', [ask, row('error', 'x', { kind: 'session_start_failed' })], true],
    ['a second try that failed the same way', [ask, blocked, press, blocked], true],
    ['a resend of the original message was refused again', [ask, blocked, replay, blocked], true],
    ['work before the first refusal and a refused resend', [ask, row('tool', 'read'), blocked, replay, blocked], false],
    ['an earlier uncertain failure and a refused resend', [ask, failed('connection_lost_give_up'), replay, blocked], false],
    ['work on an earlier message only', [ask, row('assistant', 'done'), row('user', 'and now?'), blocked], true],
    ['a reply had begun', [ask, row('assistant', 'Looking'), blocked], false],
    ['a tool had run', [ask, row('tool', 'read'), blocked], false],
    ['a tool had run before the first try failed', [ask, row('tool', 'read'), blocked, press, blocked], false],
    ['an earlier try may have reached the agent', [ask, failed('connection_lost_give_up'), press, blocked], false],
    ['a lost connection', [ask, failed('connection_lost_give_up')], false],
    ['a stalled turn', [ask, failed('turn_stalled_give_up')], false],
    ['a restart', [ask, failed('turn_interrupted_restart')], false],
    ['a deleted profile, whose own text names Resume', [ask, failed('kiro_profile_gone')], false],
    ['a message sent after the error', [ask, blocked, row('user', 'again')], false],
    ['the message is above the loaded rows', [blocked], false],
    ['no error', [ask], false],
  ])('%s', (_name, rows, expected) => {
    expect(messageNeverGotThrough(rows)).toBe(expected)
  })
})
