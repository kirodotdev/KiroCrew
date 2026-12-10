/**
 * A chat start refused because the install the gateway runs from was removed
 * (`install_removed`). Every start fails the same way until Kiro Crew restarts.
 * When the gateway says a restart from it can run (`notice_args.restart: 1`),
 * the card is one sentence naming its restart button, and the button restarts.
 * When none can (`restart: 0`), the card says to quit and open Kiro Crew again,
 * with no button. A surface that cannot drive the gateway (a pane, an embed)
 * keeps the plain restart sentence.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'
import { ApiError } from '../api/apiError'
import { ErrorCard } from '../pages/chat/ErrorCard'
import { installRemovedCanRestart, resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import { i18nT } from '../i18n/t'
import type { ChatMessage } from '../types'

afterEach(cleanup)

const REMOVED = 'The files Kiro Crew is running from were removed.'
const RESTART_SENTENCE = `${REMOVED} Restart Kiro Crew, then send your message again.`
const QUIT_SENTENCE = `${REMOVED} Quit Kiro Crew and open it again, then send your message again.`
const COST_LINE = 'A restart interrupts everything running on the gateway, including your other chats. A reply the restart cuts off can be resumed afterwards.'

const row = (restart: number | undefined, content = RESTART_SENTENCE) => ({
  role: 'error',
  cls: '',
  content,
  meta: { notice: 'install_removed', notice_args: restart === undefined ? {} : { restart } },
}) as ChatMessage

const withClient = (ui: ReactElement) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false } } })}>{ui}</QueryClientProvider>)

const button = () => screen.getByTestId('error-card-restart-gateway')
const armAndConfirm = () => { fireEvent.click(button()); fireEvent.click(button()) }
const label = () => i18nT('pages.settings.aboutPanel.restart_gateway')

describe('the install_removed copy', () => {
  const textOf = (m: ChatMessage) => resolveGatewayNotice(m, [m], 0)?.text

  it('reads as one sentence that says what to do, by whether a restart can run', () => {
    expect(textOf(row(1))).toBe(RESTART_SENTENCE)
    expect(textOf(row(0, QUIT_SENTENCE))).toBe(QUIT_SENTENCE)
    // A row written before the flag keeps the restart sentence.
    expect(textOf(row(undefined))).toBe(RESTART_SENTENCE)
    for (const r of [row(1), row(0, QUIT_SENTENCE)]) {
      const text = textOf(r) ?? ''
      expect(text).not.toMatch(/python|Errno|\/|, so /i)
    }
  })

  it('offers the button only where the gateway said a restart can run', () => {
    expect(installRemovedCanRestart(row(1))).toBe(true)
    expect(installRemovedCanRestart(row(0))).toBe(false)
    expect(installRemovedCanRestart(row(undefined))).toBe(false)
  })
})

describe('the install_removed card', () => {
  const renderCard = (onRestartGateway?: () => Promise<unknown>) =>
    withClient(
      <ErrorCard
        content={RESTART_SENTENCE}
        meta={row(1).meta}
        installRemovedRestart
        onRestartGateway={onRestartGateway}
      />,
    )

  it('names the button it shows, keeps the cost line above it, and offers no Resume', () => {
    renderCard(() => Promise.resolve())
    expect(screen.getByTestId('error-card-session-start-prose')).toHaveTextContent(
      i18nT('pages.chat.gatewayNotice.install_removed_press', { button: label() }),
    )
    expect(screen.getByTestId('error-card-session-start-prose')).toHaveTextContent(`${REMOVED} Press ${label()}, then send your message again.`)
    expect(button()).toHaveTextContent(label())
    // The press stops other chats' running turns: the same cost line as the
    // repeat-start card, above the button.
    const cost = screen.getByTestId('error-card-session-start-restart-hint')
    expect(cost).toHaveTextContent(COST_LINE)
    // Its own line: the repeat card's first sentence would repeat the red one.
    expect(cost).not.toHaveTextContent(i18nT('pages.chat.errorCard.session_start_repeat_restart_hint'))
    expect(cost.compareDocumentPosition(button()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByTestId('error-card-continue')).toBeNull()
  })

  it('a press that failed in a way a second press can fix keeps the cost line beside the button', async () => {
    renderCard(() => Promise.reject(new Error('network down')))
    armAndConfirm()
    await screen.findByTestId('error-card-restart-failed')
    expect(screen.getByTestId('error-card-restart-retry-hint')).toBeInTheDocument()
    expect(screen.getByTestId('error-card-session-start-restart-hint')).toHaveTextContent(COST_LINE)
    expect(button()).toBeInTheDocument()
  })

  it('restarts on the confirmed press', async () => {
    const restart = vi.fn(() => Promise.resolve({ ok: true, status: 'restarting' }))
    renderCard(restart)
    armAndConfirm()
    expect(await screen.findByTestId('error-card-restarting')).toBeInTheDocument()
    expect(restart).toHaveBeenCalledTimes(1)
  })

  it('a restart target that went away later drops the button and leaves the quit-and-open step', async () => {
    const sentence = 'Cannot restart: invalid Python executable path'
    renderCard(() => Promise.reject(new ApiError(409, sentence, JSON.stringify({ ok: false, error: sentence, code: 'restart_interpreter_missing' }))))
    armAndConfirm()
    await screen.findByTestId('error-card-restart-failed')
    // The quit step becomes the red line itself, said once, and the card no
    // longer tells the person to press a button it has removed.
    expect(screen.getByTestId('error-card-session-start-prose')).toHaveTextContent(QUIT_SENTENCE)
    expect(screen.getByTestId('error-card')).not.toHaveTextContent(/Press/)
    expect(screen.getByTestId('error-card').textContent?.split(QUIT_SENTENCE).length).toBe(2)
    expect(screen.queryByTestId('error-card-restart-gateway')).toBeNull()
    expect(screen.queryByTestId('error-card-session-start-repeat-hint')).toBeNull()
  })

  it('the quit line shows no cause sentence from the server', async () => {
    const sentence = 'Cannot restart: invalid Python executable path'
    renderCard(() => Promise.reject(new ApiError(409, sentence, JSON.stringify({ ok: false, error: sentence, code: 'restart_interpreter_missing' }))))
    armAndConfirm()
    const notice = await screen.findByTestId('error-card-restart-failed')
    expect(notice).not.toHaveTextContent(sentence)
  })

  it('a viewer the owner gate refuses gets the line for whoever runs the gateway, with no button', async () => {
    renderCard(() => Promise.reject(new ApiError(403, 'Forbidden', '')))
    armAndConfirm()
    await screen.findByTestId('error-card-restart-failed')
    expect(screen.getByTestId('error-card-restart-refused-hint')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-restart-gateway')).toBeNull()
    // Only the cause stays in the red line: the press it named is gone.
    expect(screen.getByTestId('error-card-session-start-prose')).toHaveTextContent(new RegExp(`^${REMOVED.replace(/\./g, '\\.')}$`))
    expect(screen.getByTestId('error-card')).not.toHaveTextContent(/Press/)
  })

  it('a surface that cannot drive the gateway keeps the restart sentence, with no button', () => {
    renderCard(undefined)
    expect(screen.getByTestId('error-card')).toHaveTextContent(RESTART_SENTENCE)
    expect(screen.queryByTestId('error-card-restart-gateway')).toBeNull()
  })

  it('with no restart target the card says to quit and open again, with no button', () => {
    withClient(<ErrorCard content={QUIT_SENTENCE} meta={row(0, QUIT_SENTENCE).meta} onRestartGateway={() => Promise.resolve()} />)
    expect(screen.getByTestId('error-card')).toHaveTextContent(QUIT_SENTENCE)
    expect(screen.queryByTestId('error-card-restart-gateway')).toBeNull()
  })
})
