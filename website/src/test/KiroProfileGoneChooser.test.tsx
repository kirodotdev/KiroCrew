import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api, type KasLoginStatus } from '../api/client'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { useKasLoginStatus } from '../hooks/useKasLogin'
import type { ChatMessage } from '../types'
import { renderWithProviders } from './helpers'

// The app loads the error card on first use (lazyErrorCard.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyErrorCard', async () => ({ ErrorCard: (await import('../pages/chat/ErrorCard')).ErrorCard }))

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
// After this page was opened, whatever today is.
let second = 0

const row = (over: Partial<ChatMessage> = {}): ChatMessage =>
  ({ role: 'error', content: 'x', cls: '', ts: new Date(Date.UTC(2099, 0, 1, 0, 0, ++second)).toISOString(), meta: { notice: 'kiro_profile_gone' }, ...over }) as ChatMessage

/** Says when the page has read the sign-in's status, which the chooser waits for. */
function StatusRead() {
  return useKasLoginStatus().data ? <span data-testid="status-read" /> : null
}

/** The chat row for *messages*' first message, as the main transcript draws it. */
function show(messages: ChatMessage[], { canChange = true, signIn = true, resume = false } = {}) {
  vi.mocked(api.kasLoginStatus).mockResolvedValue({ authenticated: true, can_change_profile: canChange } as KasLoginStatus)
  const registry = mergeRenderers(createTranscriptRenderers({
    onOpenSignIn: signIn ? () => {} : undefined,
    ...(resume ? { onContinue: () => {}, continuable: true, interrupted: true } : {}),
  }))
  const tree = (rows: ChatMessage[]) => {
    const ctx = { messages: rows, index: 0, key: 'k', row: (node: unknown) => node } as unknown as MessageRenderContext
    return <>{resolveRenderer(rows[0], registry)?.render(rows[0], ctx)}<StatusRead /></>
  }
  const view = renderWithProviders(tree(messages))
  return { ...view, next: (rows: ChatMessage[]) => view.rerender(tree(rows)) }
}

// The status read, then the profile list: two requests in a row.
const chooser = () => screen.findByTestId('kas-profile-choice', undefined, { timeout: 5000 })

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
    const choice = await chooser()
    expect(screen.queryByTestId('kiro-profile-change')).toBeNull()
    // It says why it opened, then what the change does, as in Settings.
    expect(within(choice).getByTestId('kas-profile-choice-intro')).toHaveTextContent(
      'Your Kiro profile is no longer available. Choose another one. Chats that use this Kiro sign-in switch to the new profile at their next message. Their credits then count against the new profile.',
    )
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))
    await waitFor(() => expect(screen.queryByTestId('kiro-profile-change-dialog')).toBeNull())
    expect(poll).toHaveBeenCalledWith('choice-1', OTHER)
    expect(begin).toHaveBeenCalledTimes(1)
  })

  it('opens once per row', async () => {
    const message = row()
    const first = show([message])
    await chooser()
    first.unmount()
    show([message])
    await screen.findByTestId('status-read')
    expect(begin).toHaveBeenCalledTimes(1)
  })

  it('opens again when Resume is refused too, though both draw as one card', async () => {
    const message = row()
    const view = show([message])
    fireEvent.click(within(await chooser()).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByTestId('kas-profile-choice')).toBeNull())
    view.next([message, row()])
    await chooser()
    expect(begin).toHaveBeenCalledTimes(2)
  })

  it('does not call a profile gone that is listed after all', async () => {
    begin.mockResolvedValue({
      login_id: 'choice-1',
      profiles: [{ arn: OTHER, name: 'Kiro US', region: 'us-east-1' }, { arn: GONE, name: 'Kiro old', region: 'us-east-1' }],
      selected: GONE,
      current: GONE,
    })
    show([row()])
    expect(within(await chooser()).getByTestId('kas-profile-choice-intro')).not.toHaveTextContent('no longer available')
  })

  it('drops its instruction once a later turn has answered', () => {
    const answer = row({ role: 'assistant', content: 'done', meta: { turn_stats: { duration: 1 } } } as Partial<ChatMessage>)
    show([row(), answer])
    expect(screen.getByTestId('notice-card')).toHaveTextContent(/^Your Kiro profile is no longer available\.$/)
    expect(screen.queryByTestId('error-card')).toBeNull()
  })

  it('names Resume only while the card offers it', () => {
    const message = row()
    show([message], { resume: true })
    expect(screen.getByTestId('error-card')).toHaveTextContent(
      'Your Kiro profile is no longer available. Choose another one in Settings → Kiro account, then press Resume.',
    )
    expect(screen.getByTestId('error-card-continue')).toBeInTheDocument()
    cleanup()
    show([message])
    expect(screen.getByTestId('error-card')).toHaveTextContent('then send your message again.')
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it.each([
    ['a row from before the page was opened', () => [row({ ts: '2020-01-01T00:00:00Z' })], {}],
    ['an older row', () => [row(), row({ content: 'y', meta: undefined })], {}],
    ['a refusal a later answer is past', () => [row(), row({ role: 'assistant', content: 'done', meta: undefined })], {}],
    ['another refusal', () => [row({ meta: { notice: 'signed_in_refused' } } as Partial<ChatMessage>)], {}],
    ['a person who may not change the profile', () => [row()], { canChange: false }],
    ['a surface without this gateway\'s sign-in', () => [row()], { signIn: false }],
  ])('stays closed for %s', async (_name, messages, options) => {
    show(messages(), options)
    await screen.findByTestId('status-read')
    expect(begin).not.toHaveBeenCalled()
  })
})
