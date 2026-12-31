/** Retry or Resume under the newest error: Retry only where the gateway says the press sends the message again. */
import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import { resumeSaysRetry } from '../pages/chat/transcriptRenderers'

const row = (role: string, content: string, meta?: Record<string, unknown>) => ({ role, content, meta }) as unknown as ChatMessage
const ask = row('user', 'check the notes')
const failed = (notice: string) => row('error', 'x', { notice })
const notStarted = row('error', 'x', { kind: 'session_start_failed' })

describe('resumeSaysRetry', () => {
  it.each<[string, ChatMessage]>([
    ...['organization_blocked', 'sign_in_not_renewed', 'signed_in_refused', 'tools_not_ready'].map((n): [string, ChatMessage] => [n, failed(n)]),
    ['a session that did not start', notStarted],
  ])('%s', (_name, error) => {
    expect(resumeSaysRetry([ask, error], true)).toBe(true)
    // After a restart, or on an older gateway, the press only asks to go on.
    expect(resumeSaysRetry([ask, error], false)).toBe(false)
    expect(resumeSaysRetry([ask, error], undefined)).toBe(false)
  })

  it.each(['kiro_profile_gone', 'connection_lost_give_up', 'transient_throttle_give_up'])('%s keeps Resume, as its own text says', notice => {
    expect(resumeSaysRetry([ask, failed(notice)], true)).toBe(false)
  })

  it('has nothing to say without an error', () => {
    expect(resumeSaysRetry([ask], true)).toBe(false)
  })
})
