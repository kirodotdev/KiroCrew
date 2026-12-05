import { describe, expect, it } from 'vitest'
import { screen } from '@testing-library/react'

import type { MessageRenderContext } from '../../../app-sdk/messageRenderers'
import type { ChatMessage } from '../../../types'
import { createTranscriptRenderers } from '../../../pages/chat/transcriptRenderers'
import { renderWithProviders } from '../../../test/helpers'
import { KasTurnMarkerRow } from './KasTurnMarker'
import { parseKasTurnMarker } from './kasTurnMarkers'

const TOKEN = 'a'.repeat(32)
const user = (content: string) => ({ role: 'user' as const, content })

describe('parseKasTurnMarker', () => {
  it("reads the router's three marker shapes", () => {
    expect(parseKasTurnMarker(user(`[Workflow \`investigate\` completed] Kiro Agent's reply follows (observe ${TOKEN})`))).toEqual({
      kind: 'observe',
      name: 'investigate',
      status: 'completed',
    })
    expect(parseKasTurnMarker(user(`Start workflow \`triage\` in \`/repo\` (launch ${TOKEN})`))).toEqual({ kind: 'launch', name: 'triage' })
    expect(parseKasTurnMarker(user(`Reconnect workflow runs (reconnect ${TOKEN})`))).toEqual({ kind: 'reconnect' })
  })

  it('leaves everything else to the ordinary user bubble', () => {
    expect(parseKasTurnMarker(user('re-run the workflow'))).toBeNull()
    expect(parseKasTurnMarker(user('[Workflow `x` completed] see (observe 123)'))).toBeNull()
    expect(parseKasTurnMarker({ role: 'assistant', content: `Reconnect workflow runs (reconnect ${TOKEN})` })).toBeNull()
  })
})

describe('KasTurnMarkerRow', () => {
  it('draws a launch as one notice line without the token', () => {
    // Given: the launch marker of a run of triage
    // When: its row is drawn
    renderWithProviders(<KasTurnMarkerRow marker={{ kind: 'launch', name: 'triage' }} />)
    // Then: one line names the workflow and carries no token
    const row = screen.getByTestId('kas-turn-marker')
    expect(row).toHaveTextContent('Starting workflow triage')
    expect(row.textContent).not.toContain('launch')
  })
})

describe('the transcript row of a turn marker', () => {
  it("draws nothing for an observe turn, whose run-end or note row is the line, and a line for a launch", () => {
    // Given: the transcript's marker renderer, an observe turn's row and a launch's row
    const entry = createTranscriptRenderers({}).find(r => r.id === 'kas_turn_marker')
    const ctx = { key: 'k', row: (el: unknown) => el } as unknown as MessageRenderContext
    const observe = user(`[Workflow \`build-and-verify\` completed] Kiro Agent's reply follows (observe ${TOKEN})`) as ChatMessage
    const launch = user(`Start workflow \`triage\` in \`/repo\` (launch ${TOKEN})`) as ChatMessage
    // When: each row is rendered
    // Then: the observe row is claimed and draws nothing, the launch row draws its line
    expect(entry?.match?.(observe)).toBe(true)
    expect(entry?.render(observe, ctx)).toBeNull()
    expect(entry?.render(launch, ctx)).not.toBeNull()
  })
})
