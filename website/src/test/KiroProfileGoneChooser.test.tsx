import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api, type KasLoginStatus } from '../api/client'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import type { ChatMessage } from '../types'
import { renderWithProviders } from './helpers'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasLoginStatus: vi.fn(),
      kirocrewConfig: vi.fn().mockResolvedValue({ agent: { acp_backend: 'kas' } }),
      kasLoginBeginProfileChoice: vi.fn(),
      kasLoginPoll: vi.fn(),
      kasLoginCancel: vi.fn().mockResolvedValue({ ok: true }),
      sessionsUsageRefresh: vi.fn().mockRejectedValue(new Error('no refresh in this test')),
    },
  }
})

const begin = vi.mocked(api.kasLoginBeginProfileChoice)
const poll = vi.mocked(api.kasLoginPoll)
const OTHER = 'arn:aws:codewhisperer:us-east-1:111122223333:profile/OTHEROTHEROT'
const GONE = 'arn:aws:codewhisperer:us-east-1:111122223333:profile/GONEGONEGONE'
let clock = Date.now() + 1000

const row = (over: Partial<ChatMessage> = {}): ChatMessage =>
  ({ role: 'error', content: 'x', cls: '', ts: new Date((clock += 1000)).toISOString(), meta: { notice: 'kiro_profile_gone' }, ...over }) as ChatMessage

/** The chat row for *messages*' first message, as the main transcript draws it. */
function show(messages: ChatMessage[], { canChange = true, signIn = true } = {}) {
  vi.mocked(api.kasLoginStatus).mockResolvedValue({ authenticated: true, can_change_profile: canChange } as KasLoginStatus)
  const registry = mergeRenderers(createTranscriptRenderers({ onOpenSignIn: signIn ? () => {} : undefined }))
  const ctx = { messages, index: 0, key: 'k', row: (node: unknown) => node } as unknown as MessageRenderContext
  return renderWithProviders(<>{resolveRenderer(messages[0], registry)?.render(messages[0], ctx)}</>)
}

describe('the chat row of a deleted Kiro profile', () => {
  beforeEach(() => {
    begin.mockReset().mockResolvedValue({
      login_id: 'choice-1',
      profiles: [{ arn: OTHER, name: 'Kiro US', region: 'us-east-1' }],
      selected: OTHER,
      current: GONE,
    })
    poll.mockReset().mockResolvedValue({ status: 'authorized' })
  })

  it('opens the profile chooser by itself, with no new button, and stores the pick', async () => {
    show([row()])
    expect(screen.getByTestId('error-card')).toHaveTextContent('Your Kiro profile is no longer available.')
    const choice = await screen.findByTestId('kas-profile-choice')
    expect(screen.queryByTestId('kiro-profile-change')).toBeNull()
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))
    await waitFor(() => expect(screen.queryByTestId('kiro-profile-change-dialog')).toBeNull())
    expect(poll).toHaveBeenCalledWith('choice-1', OTHER)
    expect(begin).toHaveBeenCalledTimes(1)
  })

  it('opens once per row', async () => {
    const message = row()
    const first = show([message])
    await screen.findByTestId('kas-profile-choice')
    first.unmount()
    show([message])
    await waitFor(() => expect(api.kasLoginStatus).toHaveBeenCalled())
    expect(begin).toHaveBeenCalledTimes(1)
  })

  it('opens again when the next message is refused too, though both draw as one card', async () => {
    const message = row()
    const first = show([message])
    await screen.findByTestId('kas-profile-choice')
    first.unmount()
    show([message, row()])
    await waitFor(() => expect(begin).toHaveBeenCalledTimes(2))
  })

  it.each([
    ['a row from before the page was opened', () => [row({ ts: '2020-01-01T00:00:00Z' })], {}],
    ['an older row', () => [row(), row({ content: 'y', meta: undefined })], {}],
    ['another refusal', () => [row({ meta: { notice: 'signed_in_refused' } } as Partial<ChatMessage>)], {}],
    ['a person who may not change the profile', () => [row()], { canChange: false }],
    ['a surface without this gateway\'s sign-in', () => [row()], { signIn: false }],
  ])('stays closed for %s', async (_name, messages, options) => {
    show(messages(), options)
    await new Promise(resolve => setTimeout(resolve, 50))
    expect(begin).not.toHaveBeenCalled()
  })
})
