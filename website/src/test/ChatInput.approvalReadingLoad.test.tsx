// The reading view loads with a card. While it loads, or when it cannot, the card
// shows the command as sent and its answer buttons work.
import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { defaultProps, stateWithApproval } from './approvalCardFixtures'

const COMMAND = 'ls /tmp'
const view = vi.hoisted(() => {
  let fail: (error: Error) => void = () => {}
  const loading = new Promise<never>((_resolve, reject) => { fail = reject })
  return { loading, fail: (error: Error) => fail(error) }
})

vi.mock('../components/approval-reading/ReadingBody', () => view.loading)

vi.mock('../api/client', () => ({
  api: {
    approvalReading: vi.fn(() => Promise.resolve({ ok: true, raw: 'ls /tmp', losses: [], unchecked: false, steps: [] })),
    approveChatSlot: vi.fn(() => Promise.resolve({ ok: true })),
    spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
    sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
    sharedCrewMode: vi.fn(() => Promise.resolve(null)),
    sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
    sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
  },
  ApiError: class extends Error {},
}))

function draw() {
  const state = stateWithApproval()
  Object.assign(state.chat!.messages[1].meta!, { reading_id: 'r1' })
  renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
}

/** The card's answer buttons: each is there and takes a press. */
function answerable() {
  for (const name of [/^(Approve|Allow)/, /^(Reject|Deny)/]) {
    const button = screen.getAllByRole('button', { name })[0]
    expect((button as HTMLButtonElement).disabled).toBe(false)
  }
}

describe('a card whose reading view is not there', () => {
  // One test: the view's loader is shared by every card, so slow comes first.
  it('shows the command and takes an answer while the view is slow, and after it fails', async () => {
    draw()
    expect((await screen.findByTestId('approval-command')).textContent).toContain(COMMAND)
    expect(screen.queryByTestId('approval-reading')).toBeNull()
    answerable()

    view.fail(new Error('chunk gone'))

    expect(await screen.findByRole('button', { name: /try again/i })).toBeTruthy()
    expect(screen.getByTestId('approval-command').textContent).toContain(COMMAND)
    answerable()
  })
})
