/**
 * The `first_run_cards` preview on a new chat's start screen: three cards and
 * "Show more ideas" in place of the grid of four to six. Off (the default) is
 * covered by WelcomeView.test.tsx and WelcomeView.cov80.test.tsx.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import WelcomeView from '../components/WelcomeView'
import { api } from '../api/client'
import '../i18n/all'
import { i18next } from '../i18n'
import { i18nT } from '../i18n/t'
import { LANG_STORAGE_KEY } from '../i18n/detect'
import { LanguageContext, type LanguageContextValue } from '../i18n/LanguageProvider'
import { useState } from 'react'
import { useLocation } from 'react-router-dom'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { PREVIEW_EXPLORE, PREVIEW_FIRST_RUN_CARDS, cachePreviewFlag } from '../utils/previewFlags'
import { CONFIRM_DEAD_TIME_MS } from '../components/useOverLimitSendConfirm'

// The pinned clock the cards read; `later()` moves it past a card's first moments, in which a click sends nothing.
let clock = 0
const later = () => { clock += CONFIRM_DEAD_TIME_MS }

// How many features the Explore read reports untried; 0 draws no Try today entry.
const tryToday = vi.hoisted(() => ({ count: 0 }))
vi.mock('../components/milestones/useMilestones', async orig => ({ ...await orig<object>(), useTryTodayCount: () => tryToday.count }))

const FIRST_RUN = ['first_run_code', 'first_run_schedule', 'first_run_bot']
const MORE = ['suggestion_write_design_doc', 'more_idea_compare_tools', 'more_idea_summarize_document']
const text = (key: string) => i18nT(`components.welcomeView.${key}`)
/** The cards on screen, in order; the "Show more ideas" button carries no kind. */
const cardNames = () => screen.getAllByRole('button').filter(b => b.hasAttribute('data-kind')).map(b => b.textContent)
const moreButton = () => screen.queryByRole('button', { name: text('show_more_ideas') })
const serve = (list: string[]) =>
  vi.spyOn(api, 'suggestions').mockResolvedValue({ suggestions: list, generated_at: 1, stale: false })

describe('WelcomeView with the first_run_cards preview on', () => {
  beforeEach(() => {
    localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
    clock = 5_000
    vi.spyOn(Date, 'now').mockImplementation(() => clock)
  })
  afterEach(() => {
    localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    vi.restoreAllMocks()
  })

  it('shows the three first-run cards, each with its own tint, when Crew has no suggestions', async () => {
    serve([])
    const { queryClient } = renderWithProviders(<WelcomeView setInput={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryState(['suggestions'])?.status).toBe('success'))
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    const tiles = screen.getAllByRole('button').slice(0, 3).map(b => b.querySelector('span')!.className)
    expect(tiles[0]).toContain('text-accent')
    expect(tiles[1]).toContain('text-warn-text')
    expect(tiles[2]).toContain('text-info-text')
    expect(screen.getByTestId('crew-member-mark')).toBeInTheDocument()
  })

  it('links the look and the role in Settings until Crew has suggestions of its own', async () => {
    serve([])
    const { unmount } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
    await waitFor(() => expect(screen.getByTestId('setup-links')).not.toHaveClass('invisible'))
    expect(screen.getByRole('link', { name: 'Pick your look' })).toHaveAttribute('href', '/settings/display/appearance')
    expect(screen.getByRole('link', { name: 'Tell Kiro about you' })).toHaveAttribute('href', '/settings/chat/aboutyou')
    unmount()

    serve(['Fix the flaky login test'])
    renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-b" />)
    expect(await screen.findByRole('button', { name: 'Fix the flaky login test' })).toBeInTheDocument()
    expect(screen.queryByTestId('setup-links')).toBeNull()
  })

  it('keeps the row of links when a later answer comes, and puts it out of sight under the added cards', async () => {
    serve([])
    const { queryClient } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
    await waitFor(() => expect(screen.getByTestId('setup-links')).not.toHaveClass('invisible'))
    act(() => { queryClient.setQueryData(['suggestions'], { suggestions: ['Fix the flaky login test'], generated_at: 2, stale: false }) })
    expect(screen.getByTestId('setup-links')).not.toHaveClass('invisible')
    fireEvent.click(moreButton()!)
    expect(screen.getByTestId('setup-links')).toHaveClass('invisible')
  })

  it('asks the page around the chat before a link leaves it, so an unsaved edit there stays', async () => {
    serve([])
    const mayLeave = vi.fn(() => false)
    const Page = () => {
      useRegisterNavigationLeaveGuard(mayLeave)
      return <><output>{useLocation().pathname}</output><WelcomeView setInput={vi.fn()} chatKey="chat-a" /></>
    }
    renderWithProviders(<NavigationLeaveGuardProvider><Page /></NavigationLeaveGuardProvider>, { route: '/artifacts/notes' })
    await waitFor(() => expect(screen.getByTestId('setup-links')).not.toHaveClass('invisible'))
    for (const name of ['Pick your look', 'Tell Kiro about you']) fireEvent.click(screen.getByRole('link', { name }))
    expect(mayLeave).toHaveBeenCalledTimes(2)
    expect(screen.getByText('/artifacts/notes')).toBeInTheDocument()
    mayLeave.mockReturnValue(true)
    fireEvent.click(screen.getByRole('link', { name: 'Pick your look' }))
    expect(screen.getByText('/settings/display/appearance')).toBeInTheDocument()
  })

  it.each([['the preview off', '/chat'], ['a pop-out chat', '/popout/chat/a'], ['an embedded chat', '/embed/chat/a']])('draws no links with %s', async (_why, route) => {
    if (route === '/chat') localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    serve([])
    const { queryClient } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />, { route })
    await waitFor(() => expect(queryClient.getQueryState(['suggestions'])?.status).toBe('success'))
    expect(screen.queryByTestId('setup-links')).toBeNull()
  })

  it('"Show more ideas" adds three cards below, moves focus to the first, and a new chat starts with three again', async () => {
    serve([])
    const setInput = vi.fn()
    const onSend = vi.fn()
    const { rerender } = renderWithProviders(<WelcomeView setInput={setInput} onSend={onSend} chatKey="chat-a" />)
    const topGrid = (await screen.findByRole('button', { name: text(FIRST_RUN[0]) })).closest('.grid')!
    later()
    fireEvent.click(moreButton()!)
    expect(cardNames()).toEqual([...FIRST_RUN, ...MORE].map(text))
    expect(moreButton()).toBeNull()
    const firstAdded = screen.getByRole('button', { name: text(MORE[0]) })
    expect(firstAdded).toHaveFocus()
    // The added grid follows the button's box, so a second click on that box lands on no card.
    expect(screen.getByTestId('show-more-ideas').parentElement!.nextElementSibling).toBe(screen.getByTestId('more-ideas'))
    // Right after the press a click on an added card sends nothing; a top card sends.
    fireEvent.click(firstAdded)
    fireEvent.click(firstAdded, { detail: 1 })
    expect(onSend).not.toHaveBeenCalled()
    fireEvent.click(topGrid.querySelector('button')!)
    expect(onSend.mock.calls).toEqual([[text(FIRST_RUN[0])]])
    await act(async () => {})
    onSend.mockClear()
    later()
    // The Enter that pressed the button, still held, is stopped on the card; a fresh press is not.
    expect(fireEvent.keyDown(firstAdded, { key: 'Enter', repeat: true })).toBe(false)
    expect(fireEvent.keyDown(firstAdded, { key: 'Enter' })).toBe(true)
    // The second click of a double click on the button lands on a card it added: nothing is sent.
    fireEvent.click(firstAdded, { detail: 2 })
    expect(onSend).not.toHaveBeenCalled()
    fireEvent.click(firstAdded)
    expect(onSend.mock.calls).toEqual([[text(MORE[0])]])
    expect(setInput).not.toHaveBeenCalled()
    // The top three do not move: the added cards are out of the flow, and the
    // pressed button keeps its box, so the block above them keeps its height.
    expect(topGrid.querySelectorAll('button')).toHaveLength(3)
    expect(screen.getByTestId('more-ideas')).toHaveClass('absolute')
    expect(screen.getByTestId('more-ideas')).toContainElement(firstAdded)
    expect(screen.getByTestId('show-more-ideas')).toHaveClass('invisible')

    rerender(<WelcomeView setInput={setInput} onSend={onSend} chatKey="chat-b" />)
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    expect(moreButton()).not.toBeNull()
    // Opened in the second chat too, the first chat's ideas are still open on
    // the way back, and focus is not taken.
    fireEvent.click(moreButton()!)
    act(() => { (document.activeElement as HTMLElement).blur() })
    rerender(<WelcomeView setInput={setInput} onSend={onSend} chatKey="chat-a" />)
    expect(cardNames()).toEqual([...FIRST_RUN, ...MORE].map(text))
    expect(screen.getByRole('button', { name: text(MORE[0]) })).not.toHaveFocus()
  })

  it('turns the cards off while nothing can be sent, so a click never replaces a draft', async () => {
    serve([])
    const setInput = vi.fn()
    const { rerender } = renderWithProviders(<WelcomeView setInput={setInput} />)
    const card = await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    expect(card).toBeDisabled()
    fireEvent.click(card)
    expect(setInput).not.toHaveBeenCalled()
    // Turned on again, the cards take no click in their first moments.
    const onSend = vi.fn()
    later()
    rerender(<WelcomeView setInput={setInput} onSend={onSend} />)
    fireEvent.click(card)
    expect(onSend).not.toHaveBeenCalled()
    later()
    fireEvent.click(card)
    expect(onSend).toHaveBeenCalledTimes(1)
    rerender(<WelcomeView setInput={setInput} />)
    // The added cards are off too, so focus goes to their group, not nowhere.
    fireEvent.click(moreButton()!)
    expect(screen.getByTestId('more-ideas')).toHaveFocus()
  })

  it('shows each card\'s full text beside its icon, in a card only as high as they need', async () => {
    serve([])
    renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={vi.fn()} />)
    const card = await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    expect(card.innerHTML).not.toMatch(/truncate|line-clamp/)
    // Icon left of the text and both centered at every window size: no stacked
    // column, no fixed or minimum height. The cell stretches to its row's height.
    expect(card).toHaveClass('flex-row', 'items-center')
    expect(card.className).not.toMatch(/:absolute|flex-col|items-start|min-h-/)
    expect(card.parentElement).toHaveClass('flex')
    expect(card.parentElement!.className).not.toMatch(/108px/)
  })

  it('draws "Show more ideas" as plain muted text on a real button', async () => {
    serve([])
    renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={vi.fn()} />)
    await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    const button = moreButton()!
    expect(button.tagName).toBe('BUTTON')
    expect(button).toHaveClass('border-none', 'bg-transparent', 'text-[12px]', 'text-muted', 'hover:text-text')
    expect(button.className).not.toMatch(/text-\[13px\]|hover:bg-bg-hover|outline-/)
    expect(button.parentElement).toHaveClass('justify-center')
  })

  it('decides on Try today before the cards are drawn: a late count replaces no card on screen', async () => {
    serve([])
    localStorage.setItem(PREVIEW_EXPLORE, '1')
    const { rerender } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
    await screen.findByRole('button', { name: text(FIRST_RUN[2]) })
    tryToday.count = 2
    onTestFinished(() => { tryToday.count = 0; localStorage.removeItem(PREVIEW_EXPLORE) })
    rerender(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
    expect(screen.queryByTestId('try-today-entry')).toBeNull()
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    rerender(<WelcomeView setInput={vi.fn()} chatKey="chat-b" />)
    // Nothing can be sent: the card is off with the rest of its row.
    expect(screen.getByTestId('try-today-entry')).toBeDisabled()
    rerender(<WelcomeView setInput={vi.fn()} onSend={vi.fn()} chatKey="chat-b" />)
    expect(screen.getByTestId('try-today-entry')).toBeEnabled()
    expect(cardNames()).toEqual(FIRST_RUN.slice(0, 2).map(text))
    // Explore turned off elsewhere: the card stays where it is, and is off.
    act(() => { cachePreviewFlag(PREVIEW_EXPLORE, false) })
    expect(screen.getByTestId('try-today-entry')).toBeDisabled()
  })

  it.each([
    ['a first-run card', [], FIRST_RUN.map(text), MORE.map(text)],
    ['Crew\'s third suggestion', ['zzq one', 'zzq two', 'zzq three', 'zzq four'], ['zzq one', 'zzq two', 'zzq three'], ['zzq four']],
  ])('puts the card Try today takes the place of first behind "Show more ideas": %s', async (_name, served, top, more) => {
    serve(served)
    tryToday.count = 2
    onTestFinished(() => { tryToday.count = 0 })
    const onSend = vi.fn()
    renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={onSend} />)
    await screen.findByRole('button', { name: top[0] })
    expect(cardNames()).toEqual(top.slice(0, 2))
    expect(screen.getByTestId('try-today-entry')).toBeInTheDocument()
    fireEvent.click(moreButton()!)
    expect(cardNames()).toEqual([...top, ...more])
    const back = screen.getByRole('button', { name: top[2] })
    expect(back).toHaveFocus()
    // Two in a row with it, and no row of three buttons.
    expect(screen.getByTestId('more-ideas')).toHaveClass('sm:grid-cols-2')
    later()
    fireEvent.click(back)
    expect(onSend.mock.calls).toEqual([[top[2]]])
  })

  it('keeps "Show more ideas" open across a visit to a chat with messages, and takes no focus on the way back', async () => {
    serve([])
    const Page = ({ start, chat = 'chat-a' }: { start: boolean; chat?: string }) => {
      const [openIn, setOpenIn] = useState<readonly string[]>([])
      return <><input aria-label="zzq box" />{start && <WelcomeView setInput={vi.fn()} onSend={vi.fn()} chatKey={chat || undefined} moreOpenIn={openIn} setMoreOpenIn={setOpenIn} />}</>
    }
    const { rerender } = renderWithProviders(<Page start />)
    await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    fireEvent.click(moreButton()!)
    rerender(<Page start={false} />)
    expect(screen.queryAllByRole('button')).toEqual([])
    act(() => { screen.getByLabelText('zzq box').focus() })
    rerender(<Page start />)
    expect(cardNames()).toEqual([...FIRST_RUN, ...MORE].map(text))
    expect(screen.getByLabelText('zzq box')).toHaveFocus()
    // A start screen with no chat yet: its press is not carried to the next one.
    rerender(<Page start chat="" />)
    fireEvent.click(moreButton()!)
    rerender(<Page start={false} />)
    rerender(<Page start chat="" />)
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
  })

  it('leaves the card area empty for at most a second, then keeps the cards it drew while that start screen is on screen', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    vi.spyOn(api, 'suggestions').mockReturnValue(new Promise(() => {}))
    const { queryClient, rerender } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
    expect(screen.queryAllByRole('button')).toEqual([])
    act(() => { vi.advanceTimersByTime(1000) })
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    // The error line has its place already, hidden, so a late failure moves no card.
    const place = screen.getByTestId('suggestions-error-place')
    expect(place).toHaveClass('invisible')
    expect(screen.queryByRole('alert')).toBeNull()
    // Crew's suggestions arrive late: the cards on screen stay.
    act(() => { queryClient.setQueryData(['suggestions'], { suggestions: ['zzq one', 'zzq two', 'zzq three'], generated_at: 1, stale: false }) })
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    rerender(<WelcomeView setInput={vi.fn()} chatKey="chat-b" />)
    expect(cardNames()).toEqual(['zzq one', 'zzq two', 'zzq three'])
  })

  it('shows a late failure in the place the error line already had, and keeps the cards', async () => {
    let fail = (_: Error) => {}
    vi.spyOn(api, 'suggestions').mockReturnValue(new Promise((_, reject) => { fail = reject }))
    renderWithProviders(<WelcomeView setInput={vi.fn()} />)
    await screen.findByRole('button', { name: text(FIRST_RUN[0]) }, { timeout: 3000 })
    const place = screen.getByTestId('suggestions-error-place')
    expect(place).toHaveAttribute('aria-hidden', 'true')
    expect(screen.queryByRole('alert')).toBeNull()
    fail(new Error('zzq down'))
    expect(await screen.findByRole('alert')).toHaveTextContent(text('suggestions_failed_to_load'))
    expect(place).toContainElement(screen.getByRole('alert'))
    expect(place).not.toHaveClass('invisible')
    expect(place).not.toHaveAttribute('aria-hidden')
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
  })

  it('a double click on a card sends once', async () => {
    serve([])
    const onSend = vi.fn(() => new Promise(() => {}))
    renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={onSend} />)
    const card = await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    later()
    fireEvent.click(card)
    fireEvent.click(card)
    expect(onSend).toHaveBeenCalledTimes(1)
  })

  it('shows the first three of Crew\'s suggestions and the rest behind the button', async () => {
    serve(['zzq one', 'zzq two', 'zzq three', 'zzq four', 'zzq five'])
    renderWithProviders(<WelcomeView setInput={vi.fn()} />)
    await screen.findByRole('button', { name: 'zzq one' })
    expect(cardNames()).toEqual(['zzq one', 'zzq two', 'zzq three'])
    fireEvent.click(moreButton()!)
    expect(cardNames()).toEqual(['zzq one', 'zzq two', 'zzq three', 'zzq four', 'zzq five'])
    // With no Try today card the added cards stand three in a row, as before.
    expect(screen.getByTestId('more-ideas')).toHaveClass('sm:grid-cols-3')
  })

  it('a click sends the card\'s text once and leaves the message box alone', async () => {
    serve([])
    const setInput = vi.fn()
    const onSend = vi.fn()
    renderWithProviders(<WelcomeView setInput={setInput} onSend={onSend} />)
    const card = await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    // In the card's first moments a click sends nothing.
    fireEvent.click(card)
    expect(onSend).not.toHaveBeenCalled()
    later()
    fireEvent.click(card)
    expect(onSend.mock.calls).toEqual([[text(FIRST_RUN[0])]])
    expect(setInput).not.toHaveBeenCalled()
  })

  it.each([[true, 'first_run_code_signed_in'], [false, 'first_run_code']])('words the code card by GitHub\'s sign-in (%s), and a click sends it', async (github_signed_in, key) => {
    vi.spyOn(api, 'suggestions').mockResolvedValue({ suggestions: [], generated_at: 1, stale: false, github_signed_in })
    const onSend = vi.fn()
    renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={onSend} />)
    const card = await screen.findByRole('button', { name: text(key) })
    expect(cardNames()).toEqual([key, ...FIRST_RUN.slice(1)].map(text))
    later()
    fireEvent.click(card)
    expect(onSend.mock.calls).toEqual([[text(key)]])
  })

  it('starts a card\'s first moments again after the preview goes off and on, and in another chat', async () => {
    serve([])
    const onSend = vi.fn()
    const { rerender } = renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={onSend} chatKey="chat-a" />)
    await screen.findByRole('button', { name: text(FIRST_RUN[0]) })
    later()
    const clickFirst = () => fireEvent.click(screen.getByRole('button', { name: text(FIRST_RUN[0]) }))
    for (const change of [
      () => { act(() => { cachePreviewFlag(PREVIEW_FIRST_RUN_CARDS, false) }); act(() => { cachePreviewFlag(PREVIEW_FIRST_RUN_CARDS, true) }) },
      () => rerender(<WelcomeView setInput={vi.fn()} onSend={onSend} chatKey="chat-b" />),
    ]) {
      change()
      clickFirst()
      expect(onSend).not.toHaveBeenCalled()
      later()
      clickFirst()
      expect(onSend).toHaveBeenCalledTimes(1)
      await act(async () => {})
      onSend.mockClear()
    }
  })

  it('leaves out a suggestion the gateway would run as a command, a saved prompt or a skill', async () => {
    serve(['/goal x', '@notes x', 'Use $deploy', 'Compare plans under US$50', 'zzq plain'])
    renderWithProviders(<WelcomeView setInput={vi.fn()} />)
    await screen.findByRole('button', { name: 'zzq plain' })
    // "US$50" is no skill's name to the gateway, so it goes out as plain text and shows.
    expect(cardNames()).toEqual(['Compare plans under US$50', 'zzq plain', text(FIRST_RUN[0])])
    // Preview off, a click only fills the message box: all five show.
    act(() => { cachePreviewFlag(PREVIEW_FIRST_RUN_CARDS, false) })
    expect(cardNames()).toEqual(['/goal x', '@notes x', 'Use $deploy', 'Compare plans under US$50', 'zzq plain'])
  })

  it('draws the cards again in the new language after a language switch, and a click sends the new text', async () => {
    serve([])
    onTestFinished(async () => { localStorage.removeItem(LANG_STORAGE_KEY); await act(async () => { await i18next.changeLanguage('en') }) })
    const onSend = vi.fn()
    const { rerender } = renderWithProviders(<WelcomeView setInput={vi.fn()} onSend={onSend} chatKey="chat-a" />)
    const english = text(FIRST_RUN[0])
    await screen.findByRole('button', { name: english })
    // The choice, then its texts: the answer was written for no language, so the cards wait their second.
    localStorage.setItem(LANG_STORAGE_KEY, 'de')
    await act(async () => { await i18next.changeLanguage('de') })
    rerender(<WelcomeView setInput={vi.fn()} onSend={onSend} chatKey="chat-a" />)
    const german = text(FIRST_RUN[0])
    expect(german).not.toBe(english)
    await screen.findByRole('button', { name: german }, { timeout: 3000 })
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    later()
    fireEvent.click(screen.getByRole('button', { name: german }))
    expect(onSend.mock.calls).toEqual([[german]])
  })

  describe('after a change of the language', () => {
    const OLD = ['zzq old one', 'zzq old two', 'zzq old three']
    const NEW = ['zzq neu eins', 'zzq neu zwei', 'zzq neu drei']
    const answer = (language: string | undefined, suggestions: string[]) => ({ suggestions, generated_at: 1, stale: false, language })
    /** The page's own choice of language, as the picker stores it; '' is Auto. */
    const choose = (code: string) => { if (code) localStorage.setItem(LANG_STORAGE_KEY, code); else localStorage.removeItem(LANG_STORAGE_KEY) }
    /** The chosen language's texts arrive on the page, as after the catalog's load. */
    const texts = (code: string) => act(async () => { await i18next.changeLanguage(code) })
    const flush = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    beforeEach(() => {
      vi.useFakeTimers()
      onTestFinished(async () => { vi.useRealTimers(); choose(''); await texts('en') })
    })

    it('holds back the old language\'s suggestions, asks again every 15 seconds, and shows the new ones in the next new chat', async () => {
      choose('en')
      // Every answer is queued before the first render: the first read's, the two
      // after the change (one fails, one still brings the old set), then the new set.
      const read = vi.spyOn(api, 'suggestions')
        .mockResolvedValueOnce(answer('en', OLD))
        .mockRejectedValueOnce(new Error('zzq down'))
        .mockResolvedValueOnce(answer('en', OLD))
        .mockResolvedValue(answer('de', NEW))
      const onSend = vi.fn()
      const page = (chat: string) => <WelcomeView setInput={vi.fn()} onSend={onSend} chatKey={chat} />
      const { rerender } = renderWithProviders(page('chat-a'))
      await flush(0)
      // Before the change: the set written for the chosen language shows.
      expect(cardNames()).toEqual(OLD)

      // The change: no card is drawn while the page still has the English texts,
      // however long the German ones take.
      choose('de')
      rerender(page('chat-a'))
      expect(screen.queryAllByRole('button')).toEqual([])
      await flush(2000)
      expect(screen.queryAllByRole('button')).toEqual([])
      // They arrive: the answer the browser stored is for English, so the card
      // area is empty for a second more, then the first-run cards show in German.
      await texts('de')
      rerender(page('chat-a'))
      expect(text(FIRST_RUN[0])).toBe('Ein GitHub-Repo verbinden und Fehler finden')
      expect(screen.queryAllByRole('button')).toEqual([])
      await flush(1000)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))
      // The fake timers own the clock here: past the cards' first moments a click sends the new text.
      await flush(CONFIRM_DEAD_TIME_MS)
      fireEvent.click(screen.getByRole('button', { name: text(FIRST_RUN[0]) }))
      expect(onSend.mock.calls).toEqual([[text(FIRST_RUN[0])]])
      expect(read).toHaveBeenCalledTimes(1)

      // 15 seconds after the change the gateway is asked again; that read fails,
      // and the next one, 15 seconds on, still brings the old set.
      await flush(14_000 - CONFIRM_DEAD_TIME_MS)
      expect(read).toHaveBeenCalledTimes(2)
      await flush(15_000)
      expect(read).toHaveBeenCalledTimes(3)
      // A new chat waits its second too, and shows no old text.
      rerender(page('chat-b'))
      expect(screen.queryAllByRole('button')).toEqual([])
      await flush(1000)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))

      // The set for the new language arrives: the open start screen keeps its
      // cards, the next new chat shows the set, and the reads go back to 10 minutes.
      await flush(14_000)
      expect(read).toHaveBeenCalledTimes(4)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))
      rerender(page('chat-c'))
      expect(cardNames()).toEqual(NEW)
      await flush(60_000)
      expect(read).toHaveBeenCalledTimes(4)
      await flush(9 * 60_000)
      expect(read).toHaveBeenCalledTimes(5)
    })

    it.each([
      ['a first choice', undefined, '', 'de'],
      ['taking the language away', 'de', 'de', ''],
    ])('%s counts as a change, and draws the open start screen\'s cards again', async (_name, writtenFor, before, after) => {
      choose(before)
      await texts(before || 'en')
      vi.spyOn(api, 'suggestions').mockResolvedValue(answer(writtenFor, OLD))
      const { rerender } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
      await flush(0)
      // No language set and none when the set was written (or the same one): it shows.
      expect(cardNames()).toEqual(OLD)
      choose(after)
      await texts(after || 'en')
      rerender(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
      expect(screen.queryAllByRole('button')).toEqual([])
      await flush(1000)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))
    })

    it('asks again every 15 seconds after a change when the first read fails with no answer stored', async () => {
      let fail = (_: Error) => {}
      const read = vi.spyOn(api, 'suggestions').mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
        .mockResolvedValue(answer('de', NEW))
      const { rerender } = renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
      // The change comes while the first read is on its way, and that read fails.
      choose('de')
      await texts('de')
      rerender(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
      fail(new Error('zzq down'))
      await flush(0)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))
      expect(read).toHaveBeenCalledTimes(1)
      await flush(15_000)
      expect(read).toHaveBeenCalledTimes(2)
      // The answer for the new language is there: the reads go back to 10 minutes.
      await flush(60_000)
      expect(read).toHaveBeenCalledTimes(2)
    })

    /** The start screen under a language state the provider can be in, stated outright. */
    const under = (state: Partial<LanguageContextValue>) => renderWithProviders(
      <LanguageContext.Provider value={{ language: '', resolved: 'en', detected: 'en', setLanguage: () => {}, syncFailed: false, catalogFailed: false, ...state }}>
        <WelcomeView setInput={vi.fn()} chatKey="chat-a" />
      </LanguageContext.Provider>,
    )

    it('draws no card in the old language when the chosen language\'s texts fail to load', async () => {
      const read = vi.spyOn(api, 'suggestions').mockResolvedValue(answer('en', OLD))
      under({ language: 'de', resolved: 'de', catalogFailed: true })
      await flush(5000)
      expect(read).toHaveBeenCalledTimes(1)
      expect(screen.queryAllByRole('button')).toEqual([])
    })

    it('shows a failed read\'s line while the cards still wait for the chosen language\'s texts', async () => {
      vi.spyOn(api, 'suggestions').mockRejectedValue(new Error('zzq down'))
      under({ language: 'de', resolved: 'de', catalogFailed: true })
      await flush(5000)
      expect(screen.getByRole('alert')).toHaveTextContent(text('suggestions_failed_to_load'))
      expect(screen.getByTestId('suggestions-error-place')).not.toHaveAttribute('aria-hidden')
      expect(screen.getAllByRole('button').filter(b => b.hasAttribute('data-kind') || b === moreButton())).toEqual([])
    })

    it('reads a saved tag the gateway ships no texts for as no language set', async () => {
      const read = vi.spyOn(api, 'suggestions').mockResolvedValue(answer('', OLD))
      under({ language: 'pt-BR' })
      await flush(0)
      expect(cardNames()).toEqual(OLD)
      await flush(60_000)
      expect(read).toHaveBeenCalledTimes(1)
    })

    it('a padded choice of " de " draws English, so a German answer is held back and asked for again', async () => {
      const read = vi.spyOn(api, 'suggestions').mockResolvedValue(answer('de', NEW))
      under({ language: ' de ' })
      await flush(1000)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))
      await flush(15_000)
      expect(read).toHaveBeenCalledTimes(2)
    })

    it('a change from Auto to a choice without shipped texts hides the held cards until its texts are there', async () => {
      vi.spyOn(api, 'suggestions').mockResolvedValue(answer(undefined, OLD))
      const value = (state: Partial<LanguageContextValue>): LanguageContextValue =>
        ({ language: '', resolved: 'en', detected: 'en', setLanguage: () => {}, syncFailed: false, catalogFailed: false, ...state })
      const page = (state: Partial<LanguageContextValue>) => <LanguageContext.Provider value={value(state)}><WelcomeView setInput={vi.fn()} chatKey="chat-a" /></LanguageContext.Provider>
      const { rerender } = renderWithProviders(page({}))
      await flush(0)
      expect(cardNames()).toEqual(OLD)
      // The choice changes; the page still has the old texts, so the held cards go and none is drawn.
      rerender(page({ language: 'en-XA', resolved: 'en-XA' }))
      expect(screen.queryAllByRole('button')).toEqual([])
      await flush(5000)
      expect(screen.queryAllByRole('button')).toEqual([])
      // Its texts are on the page: the cards are drawn again.
      rerender(page({ language: 'en-XA', resolved: i18next.resolvedLanguage || 'en' }))
      expect(cardNames()).toEqual(OLD)
    })

    it('on Auto goes by the language the page shows', async () => {
      await texts('de')
      const read = vi.spyOn(api, 'suggestions').mockResolvedValue(answer('en', OLD))
      const { unmount } = under({ language: '', resolved: 'de', detected: 'de' })
      await flush(1000)
      expect(cardNames()).toEqual(FIRST_RUN.map(text))
      unmount()
      read.mockResolvedValue(answer('de', NEW))
      under({ language: '', resolved: 'de', detected: 'de' })
      await flush(15_000)
      expect(cardNames()).toEqual(NEW)
    })

    it('on Auto rereads soon after an answer without a tag that is for another language', async () => {
      await texts('de')
      const read = vi.spyOn(api, 'suggestions').mockResolvedValue({ ...answer('', []), language_changed: true })
      under({ language: '', resolved: 'de', detected: 'de' })
      await flush(1000)
      expect(read).toHaveBeenCalledTimes(1)
      read.mockResolvedValue(answer('de', NEW))
      await flush(15_000)
      expect(read).toHaveBeenCalledTimes(2)
    })

    it('with the preview off the suggestions show whatever language they were written for, read every 10 minutes', async () => {
      localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
      choose('de')
      const read = vi.spyOn(api, 'suggestions').mockResolvedValue(answer('en', OLD))
      renderWithProviders(<WelcomeView setInput={vi.fn()} chatKey="chat-a" />)
      await flush(0)
      expect(cardNames()).toEqual(OLD)
      await flush(60_000)
      expect(read).toHaveBeenCalledTimes(1)
    })
  })

  it('with the preview off a click still fills the message box', () => {
    localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    serve([])
    const setInput = vi.fn()
    const onSend = vi.fn()
    renderWithProviders(<WelcomeView setInput={setInput} onSend={onSend} />)
    const card = screen.getByRole('button', { name: text('suggestion_daily_reminder') })
    // Off and no error, the error line is not drawn at all.
    expect(screen.queryByTestId('suggestions-error-place')).toBeNull()
    // Off, the card looks as before: stacked in a fixed-height cell in wide, tall windows.
    expect(card.className).toMatch(/:flex-col .*:items-start/)
    expect(card.parentElement!.className).toMatch(/:h-\[108px\]/)
    // Off, a held key is not stopped.
    expect(fireEvent.keyDown(card, { key: 'Enter', repeat: true })).toBe(true)
    fireEvent.click(card)
    expect(setInput).toHaveBeenCalledWith(text('suggestion_daily_reminder'))
    expect(onSend).not.toHaveBeenCalled()
  })

  it('fills up to three with first-run cards when Crew serves fewer', async () => {
    serve(['zzq only'])
    renderWithProviders(<WelcomeView setInput={vi.fn()} />)
    await screen.findByRole('button', { name: 'zzq only' })
    expect(cardNames()).toEqual(['zzq only', text(FIRST_RUN[0]), text(FIRST_RUN[1])])
  })

  it('a failed suggestions request still shows three cards and the error line', async () => {
    vi.spyOn(api, 'suggestions').mockRejectedValue(new Error('zzq down'))
    renderWithProviders(<WelcomeView setInput={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(text('suggestions_failed_to_load'))
    expect(cardNames()).toEqual(FIRST_RUN.map(text))
    expect(moreButton()).not.toBeNull()
  })
})
