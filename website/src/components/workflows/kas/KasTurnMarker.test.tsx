import { describe, expect, it } from 'vitest'
import { screen } from '@testing-library/react'

import { renderWithProviders } from '../../../test/helpers'
import { KasTurnMarkerRow } from './KasTurnMarker'
import { parseKasTurnMarker } from './kasChatParts'

const TOKEN = 'a'.repeat(32)
const RECONNECT = `Reconnect workflow runs (reconnect ${TOKEN})`
/** A `user` row the gateway wrote (`meta.kas_marker`), or one with the marks given. */
const user = (content: string, meta: Record<string, unknown> | undefined = { mid: 'm1', kas_marker: true }) => ({ role: 'user' as const, content, meta })

describe('parseKasTurnMarker', () => {
  it("reads the router's three marker shapes", () => {
    expect(parseKasTurnMarker(user(`[Workflow \`investigate\` completed] Kiro Agent's reply follows (observe ${TOKEN})`))).toEqual({
      kind: 'observe',
      name: 'investigate',
      status: 'completed',
    })
    expect(parseKasTurnMarker(user(`Start workflow \`triage\` in \`/repo\` (launch ${TOKEN})`))).toEqual({ kind: 'launch', name: 'triage' })
    expect(parseKasTurnMarker(user(RECONNECT))).toEqual({ kind: 'reconnect' })
  })

  it("leaves a person's message with a marker's text to their bubble", () => {
    // Given the three marker texts, each pasted whole into the composer
    const texts = [RECONNECT, `Start workflow \`triage\` in \`/repo\` (launch ${TOKEN})`, `[Workflow \`x\` completed] Kiro Agent's reply follows (observe ${TOKEN})`]
    // When the row is the bubble the composer drew, the one the gateway stored, one a rewind
    // stored, one typed in a linked channel, or a queued one a restart handed back
    const persons: (Record<string, unknown> | undefined)[] = [
      undefined,
      { sendId: 's1', optimistic: true },
      { mid: 'm1', human: true, sendId: 's1' },
      { mid: 'm1' },
      { mid: 'm1', personAuthorityWithheld: true, channelOrigin: true },
      { mid: 'm1', personAuthorityWithheld: true, turnProvenanceRestored: true },
    ]
    // Then none of them reads as the gateway's
    for (const content of texts) for (const meta of persons) expect(parseKasTurnMarker({ role: 'user', content, meta })).toBeNull()
  })

  it('reads a stored marker row that has no mark of its own by the marks its turn left', () => {
    expect(parseKasTurnMarker(user(RECONNECT, { mid: 'm1', personAuthorityWithheld: true }))).toEqual({ kind: 'reconnect' })
    expect(parseKasTurnMarker(user(RECONNECT, { mid: 'm1', drains_alone: true, turnProvenanceRestored: true }))).toEqual({ kind: 'reconnect' })
    // A queued marker a person edited keeps `drains_alone`, and is theirs.
    expect(parseKasTurnMarker(user(RECONNECT, { mid: 'm1', drains_alone: true, human: true }))).toBeNull()
  })

  it('leaves everything else to the ordinary user bubble', () => {
    expect(parseKasTurnMarker(user('re-run the workflow'))).toBeNull()
    expect(parseKasTurnMarker(user('[Workflow `x` completed] see (observe 123)'))).toBeNull()
    expect(parseKasTurnMarker({ ...user(RECONNECT), role: 'assistant' })).toBeNull()
  })
})

describe('KasTurnMarkerRow', () => {
  it('draws one notice line without the token', () => {
    renderWithProviders(<KasTurnMarkerRow marker={{ kind: 'observe', name: 'investigate', status: 'failed' }} />)
    const row = screen.getByTestId('kas-turn-marker')
    expect(row).toHaveTextContent('Workflow investigate failed')
    expect(row.textContent).not.toContain('observe')
  })

  it('renders the observe-turn verbs a step raises: update, waiting, error', () => {
    const line = (status: string) => {
      const { unmount } = renderWithProviders(<KasTurnMarkerRow marker={{ kind: 'observe', name: 'triage', status }} />)
      const text = screen.getByTestId('kas-turn-marker').textContent
      unmount()
      return text
    }
    expect(line('update')).toBe('Update from workflow triage')
    expect(line('waiting')).toBe('Workflow triage is waiting for you')
    expect(line('error')).toBe('A step in workflow triage failed')
  })
})
