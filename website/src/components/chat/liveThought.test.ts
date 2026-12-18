import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { THOUGHT_MAX_CHARS, currentThinking, thoughtLine } from './liveThought'

// Credential-shaped text is assembled at run time from fragments, as in
// sanitizeCredentialsGlued.test.ts, so no source line holds a whole credential for
// the content scanners to flag. The key id is AWS's documented example.
const AT = '@'
const AKIA_ID = ['AKIA', 'IOSFODNN7EXAMPLE'].join('')

const row = (role: string, content = '', meta?: Record<string, unknown>): ChatMessage => ({ role, content, cls: '', ...(meta ? { meta } : {}) })

describe('currentThinking reads the reasoning since the last step', () => {
  it('is the newest burst after the last tool call, past the open text row it sits above', () => {
    const rows = [row('user', 'go'), row('thinking', 'before the call'), row('tool', 'Read a.ts'), row('thinking', 'after the call'), row('streaming', 'Let me')]
    expect(currentThinking(rows)).toBe('after the call')
  })

  it('is empty while the turn has not reasoned since its last call: the burst before it is about that call', () => {
    expect(currentThinking([row('user', 'go'), row('thinking', 'before the call'), row('tool', 'Read a.ts')])).toBe('')
  })

  it('never reaches back into an earlier turn', () => {
    expect(currentThinking([row('thinking', 'last turn'), row('assistant', 'Done.'), row('user', 'next')])).toBe('')
    expect(currentThinking([row('thinking', 'last turn'), row('assistant', 'Done.'), row('nudge', '[auto-nudge cycle 2]')])).toBe('')
  })

  it("a parked send's turn starts empty: the previous turn's stamped reply ends the scan", () => {
    // The parked send's row was written above the turn that was running, so no
    // opener follows that turn's reasoning; its stamped reply is the boundary.
    const rows = [
      row('user', 'first'),
      row('user', 'second', { queuedEntryId: 'q-1' }),
      row('thinking', 'about the first message'),
      row('assistant', 'Done.', { turn_stats: { run_seconds: 4 } }),
    ]
    expect(currentThinking(rows)).toBe('')
    expect(currentThinking([...rows, row('thinking', 'about the second message')])).toBe('about the second message')
  })

  it('reads past a steer and an approval row: they interrupt the burst without ending the turn', () => {
    const rows = [row('user', 'go'), row('thinking', 'still on it'), row('user', 'also check b', { steer: true }), row('permission', 'Allow?')]
    expect(currentThinking(rows)).toBe('still on it')
  })

  it("a parked send's turn starts empty after a turn that errored or was stopped before it replied", () => {
    // Neither writes a stamped reply, so the card is where the turn before ended.
    const rows = [row('user', 'first'), row('user', 'second', { queuedEntryId: 'q-1' }), row('thinking', 'about the first message')]
    const stop = { kind: 'stop_event', id: 'stop-1', state: 'stopped' }
    const card = JSON.stringify(stop)
    const ends: ChatMessage[] = [
      row('error', 'The model service returned an error.'),
      // A live stop card carries both spellings; one read back from the transcript only `meta.kind`.
      { role: 'system', content: card, cls: card, meta: stop, kind: 'stop_event' },
      { role: 'system', content: card, cls: card, meta: stop },
      { role: 'system', content: card, cls: card, kind: 'stop_event' },
      // A reply row the runner never stamped.
      row('assistant', 'Half an answer'),
    ]
    for (const end of ends) {
      expect(currentThinking([...rows, end])).toBe('')
      expect(currentThinking([...rows, end, row('thinking', 'about the second message')])).toBe('about the second message')
    }
  })
})

describe('thoughtLine is the newest paragraph on one line', () => {
  it('takes the last paragraph and collapses its whitespace', () => {
    const text = 'First I looked at the config and found two regions.\n\nNow I need to check   whether\nthe second region is live.\n\n'
    expect(thoughtLine(text)).toBe('Now I need to check whether the second region is live.')
  })

  it('keeps the paragraph before while the newest has only just started', () => {
    const text = 'Now I need to check whether the second region is live.\n\nThe'
    expect(thoughtLine(text)).toBe('Now I need to check whether the second region is live.')
  })

  it('shows a short trace as it is when there is nothing before it', () => {
    expect(thoughtLine('The user wants')).toBe('The user wants')
    expect(thoughtLine('')).toBe('')
  })

  it('masks credential values, in a URL and on their own, and leaves the rest of the URL readable', () => {
    const password = 'hunter2-s3cret'
    const awsKey = AKIA_ID
    const line = thoughtLine(`Next I clone https://deploy:${password}${AT}git.example.com/team/repo.git with the key ${awsKey} from the env.`)
    expect(line).not.toContain(password)
    expect(line).not.toContain(awsKey)
    expect(line).toContain('[REDACTED]git.example.com/team/repo.git')
    expect(line).toBe('Next I clone [REDACTED]git.example.com/team/repo.git with the key [REDACTED] from the env.')
  })

  it('masks before it clamps, so a credential the cut would split is never shown in part', () => {
    const awsKey = AKIA_ID
    const line = thoughtLine(`${'x'.repeat(THOUGHT_MAX_CHARS - 10)} ${awsKey}`)
    expect(line).not.toContain('AKIA')
    expect(Array.from(line).length).toBeLessThanOrEqual(THOUGHT_MAX_CHARS)
  })

  it('is clamped, so a long paragraph cannot fill the DOM', () => {
    const line = thoughtLine('x'.repeat(5000))
    expect(Array.from(line)).toHaveLength(THOUGHT_MAX_CHARS)
    expect(line.endsWith('…')).toBe(true)
  })
})
