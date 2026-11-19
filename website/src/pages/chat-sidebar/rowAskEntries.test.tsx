/** The sidebar row's pinned-ask entry: when it applies, and the line it builds. */
import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import type { WaitingOnYouAsk } from '../../types'
import { actionForYouRowEntry } from './rowAskEntries'

const ask = (key: string, title: string): WaitingOnYouAsk => ({ key, ask_id: `wy-${key}`, title, detail: '', options: [], ts: 1 })

describe('actionForYouRowEntry', () => {
  it('builds the row line naming the newest pinned ask', async () => {
    const entry = actionForYouRowEntry({ waiting_on_you: [ask('a', 'Older ask'), ask('b', 'Newest ask')] }, 'row-line', 12)
    expect(entry.when).toBe(true)
    renderWithProviders(<>{entry.build()}</>)
    // The styled line replaces the plain fallback once its chunk loads; wait for it.
    expect(await screen.findByTestId('row-action-for-you', {}, { timeout: 5000 })).toHaveTextContent('Action for you · Newest ask')
  })

  it('does not apply while a question card is open', () => {
    expect(actionForYouRowEntry({ waiting_on_you: [ask('a', 'An ask')], needs_input: true }, 'row-line', 12).when).toBe(false)
  })
})
