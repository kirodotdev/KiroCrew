/**
 * Surfaces already open when an embedded pane goes offline: the Edit & Resend
 * editor's Send reads as unavailable, and an elicitation that is already
 * resolved is not held as if it still waited for an answer. Local actions in a
 * held card (copying, the hold-to-talk switch back to typing) keep working.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import UserMessage from '../pages/chat/UserMessage'
import AssistantMessage from '../pages/chat/AssistantMessage'
import ElicitationCard from '../pages/chat/ElicitationCard'
import ApprovalCard from '../components/ApprovalCard'
import { OfflineWatcher } from '../components/OfflineReading'
import { OfflineInert } from '../components/OfflineInert'
import { MicButton, HoldToTalkBar } from '../components/chat-input/VoiceControls'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { readsOfflineNow } from '../lib/offlineReading'
import { KeptPaneCard } from '../components/KeptOfflinePane'
import ShownLink from '../components/ShownLink'
import type { ChatMessage, WaitingOnYouAsk } from '../types'
import WaitingOnYouStack from '../components/waitingOnYou/WaitingOnYouStack'
import { api } from '../api/client'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

describe('surfaces open when the pane goes offline', () => {
  it('marks the open Edit & Resend editor Send offline, so the press is refused', () => {
    const onEditResend = vi.fn()
    const { store } = renderWithProviders(
      <UserMessage content="first draft" renderContent={c => <span>{c}</span>} canEdit onEditResend={onEditResend} />,
    )
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(screen.getByTitle('Edit & Resend'))
    act(() => { store.dispatch(sseDisconnected()) })
    const send = screen.getAllByRole('button').find(b => b.hasAttribute('data-offline') && b.closest('[data-role="user"]'))
    expect(send).toBeTruthy()
    expect(send!.getAttribute('aria-disabled')).toBe('true')
  })

  it('holds a pending elicitation offline and leaves a resolved one as it is', () => {
    const card = (resolved?: string) => ({
      role: 'assistant', content: '', ts: '2026-12-22T01:00:00Z',
      meta: { kind: 'elicitation', mode: 'form', server: 'weather', message: 'Which city?', request_id: 'e1', mid: 'm-e1', resolved,
        fields: [{ name: 'city', kind: 'string', required: true, title: 'City' }] },
    }) as unknown as ChatMessage
    const { store } = renderWithProviders(<><ElicitationCard message={card()} slot="s1" /><ElicitationCard message={card('accept')} slot="s1" /></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    expect(screen.getAllByText('Answer when back online')).toHaveLength(1)
  })

  it('drops the answer line from an approval once it is decided', async () => {
    const { store } = renderWithProviders(<><ApprovalCard title="ls" toolInput="" showButtons onApprove={() => Promise.resolve()} /><ApprovalCard title="pwd" toolInput="" showButtons onApprove={() => Promise.resolve()} /></>)
    act(() => { store.dispatch(sseConnected()) })
    await act(async () => { fireEvent.click(screen.getAllByText('Approve')[0]) })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(screen.getByText('Approved')).toBeTruthy()
    expect(screen.getAllByText('Answer when back online')).toHaveLength(1)
  })

  it('lets Copy through in a held field and refuses typing', () => {
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert><input aria-label="answer" defaultValue="Zurich" /></OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const field = screen.getByLabelText('answer')
    const copy = new KeyboardEvent('keydown', { key: 'c', ctrlKey: true, bubbles: true, cancelable: true })
    const type = new KeyboardEvent('keydown', { key: 'x', bubbles: true, cancelable: true })
    field.dispatchEvent(copy); field.dispatchEvent(type)
    expect(copy.defaultPrevented).toBe(false)
    expect(type.defaultPrevented).toBe(true)
  })

  it('lets a pointer select text in a held field and still refuses a held button', () => {
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert><textarea aria-label="answer" defaultValue="Zurich" /><input aria-label="count" type="number" defaultValue="3" /><button>Send</button></OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const press = (el: Element) => { const e = new Event('pointerdown', { bubbles: true, cancelable: true }); el.dispatchEvent(e); return e.defaultPrevented }
    expect(press(screen.getByLabelText('answer'))).toBe(false)
    expect(press(screen.getByLabelText('count'))).toBe(true)
    expect(press(screen.getByText('Send'))).toBe(true)
  })

  it('refuses ArrowUp in a held number field and keeps the caret keys', () => {
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert><input aria-label="count" type="number" defaultValue="3" /></OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const field = screen.getByLabelText('count')
    const up = new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true, cancelable: true })
    const left = new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true })
    field.dispatchEvent(up); field.dispatchEvent(left)
    expect(up.defaultPrevented).toBe(true)
    expect(left.defaultPrevented).toBe(false)
  })

  it('refuses a Cut and a keyless edit in a held field', () => {
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert><input aria-label="answer" defaultValue="kept" /></OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const field = screen.getByLabelText('answer')
    const cut = new Event('cut', { bubbles: true, cancelable: true })
    const edit = new Event('beforeinput', { bubbles: true, cancelable: true })
    field.dispatchEvent(cut); field.dispatchEvent(edit)
    expect(cut.defaultPrevented).toBe(true)
    expect(edit.defaultPrevented).toBe(true)
  })

  it('refuses ArrowUp in a held date field and keeps moving between its parts', () => {
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert><input aria-label="day" type="date" defaultValue="2026-12-25" /></OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const field = screen.getByLabelText('day')
    const up = new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true, cancelable: true })
    const right = new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true })
    field.dispatchEvent(up); field.dispatchEvent(right)
    expect(up.defaultPrevented).toBe(true)
    expect(right.defaultPrevented).toBe(false)
  })

  it('keeps a held URL elicitation link live offline and holds its answer buttons', () => {
    const card = {
      role: 'assistant', content: '', ts: '2026-12-22T01:00:00Z',
      meta: { kind: 'elicitation', mode: 'url', server: 'weather', message: 'Sign in', request_id: 'e3', mid: 'm-e3', url: 'https://example.com/login' },
    } as unknown as ChatMessage
    const { store } = renderWithProviders(<><OfflineWatcher /><ElicitationCard message={card} slot="s1" /></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const link = screen.getByRole('link', { name: /example\.com\/login/ })
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    link.dispatchEvent(click)
    expect(click.defaultPrevented).toBe(false)
    const held = screen.getAllByRole('button').filter(b => !b.closest('[data-offline-local]'))
    expect(held.length).toBeGreaterThan(0)
    for (const b of held) expect(b.getAttribute('aria-disabled')).toBe('true')
  })

  it('leaves a shown sign-in address live in a held region and refuses a plain one', () => {
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert>
      <ShownLink url="https://issuer.example/device" testId="local" offlineLocal />
      <ShownLink url="https://issuer.example/other" testId="held" />
    </OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const press = (id: string) => { const e = new MouseEvent('click', { bubbles: true, cancelable: true }); screen.getByTestId(id).dispatchEvent(e); return e.defaultPrevented }
    expect(press('local')).toBe(false)
    expect(press('held')).toBe(true)
  })

  it('disables a held elicitation choice offline, so its keys cannot change it', () => {
    const card = {
      role: 'assistant', content: '', ts: '2026-12-22T01:00:00Z',
      meta: { kind: 'elicitation', mode: 'form', server: 'weather', message: 'Which unit?', request_id: 'e2', mid: 'm-e2',
        fields: [{ name: 'unit', kind: 'enum', title: 'Unit', options: [{ value: 'c', label: 'Celsius' }, { value: 'f', label: 'Fahrenheit' }] }] },
    } as unknown as ChatMessage
    const { store } = renderWithProviders(<ElicitationCard message={card} slot="s1" />)
    act(() => { store.dispatch(sseConnected()) })
    const unit = () => screen.getByLabelText('Unit') as HTMLButtonElement | HTMLSelectElement
    expect(unit().disabled).toBe(false)
    act(() => { store.dispatch(sseDisconnected()) })
    expect(unit().disabled).toBe(true)
  })

  it('marks a user message Pin offline and refuses the press', () => {
    const onTogglePin = vi.fn()
    const { store } = renderWithProviders(<><OfflineWatcher /><UserMessage content="note" renderContent={c => <span>{c}</span>} messageTs="2026-12-25T12:00:00Z" onTogglePin={onTogglePin} /></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const pin = screen.getByRole('button', { name: 'Pin message' })
    expect(pin.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(pin)
    expect(onTogglePin).not.toHaveBeenCalled()
  })

  it('folds the kept-pane card into one button and opens it again', () => {
    render(<KeptPaneCard name="Peer" connecting={false} error="" report={null} onReconnect={() => {}} onHandoff={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Hide' }))
    expect(screen.queryByTestId('instances-viewport-kept-pane-tunnel')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Peer · Connection lost' }))
    expect(screen.getByTestId('instances-viewport-kept-pane-tunnel')).toBeTruthy()
  })

  it('holds the latest reply version arrows offline and keeps older replies browsable', () => {
    const variants = [{ content: 'one' }, { content: 'two' }]
    const onSwitchVariant = vi.fn()
    const { store } = renderWithProviders(<>
      <OfflineWatcher />
      <div data-testid="latest"><AssistantMessage content="two" isStreaming={false} variants={variants} variantIdx={1} onSwitchVariant={onSwitchVariant} /></div>
      <div data-testid="older"><AssistantMessage content="two" isStreaming={false} variants={variants} variantIdx={1} /></div>
    </>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const latestPrev = within(screen.getByTestId('latest')).getByRole('button', { name: 'Previous version' })
    expect(latestPrev.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(latestPrev)
    expect(onSwitchVariant).not.toHaveBeenCalled()
    const olderPrev = within(screen.getByTestId('older')).getByRole('button', { name: 'Previous version' })
    expect(olderPrev.hasAttribute('aria-disabled')).toBe(false)
    fireEvent.click(olderPrev)
    expect(within(screen.getByTestId('older')).getByText('1/2')).toBeTruthy()
  })

  it('reads a dropped socket as offline for a shortcut, and the first connect as online', () => {
    expect(readsOfflineNow({ connected: false, firstSocketPending: false })).toBe(true)
    expect(readsOfflineNow({ connected: false, firstSocketPending: true })).toBe(false)
    expect(readsOfflineNow({ connected: true, firstSocketPending: false })).toBe(false)
  })

  it('keeps the hold-to-talk switch back to typing local and marks the hold bar offline', () => {
    const touchPtt = { bar: 'idle', phase: 'idle' } as never
    const { store } = renderWithProviders(<>
      <MicButton voiceHoldMode voiceRecording={false} micIsModeSwitch transcribeInFlight={false} micHeldElsewhere={false} micBlocked={false}
        toggleVoiceMode={vi.fn()} onVoiceToggle={vi.fn()} onVoicePrewarm={undefined} disabled={false} optimizing={false} micLabel="Type" />
      <HoldToTalkBar manualHeight={null} setHoldTarget={vi.fn()} touchPtt={touchPtt} disabled={false} micBlocked={false} optimizing={false} voiceSettling={false} holdBarLabel="Hold to talk" />
    </>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    expect(screen.getByLabelText('Type').hasAttribute('data-offline')).toBe(false)
    expect(screen.getByLabelText('Hold to talk').hasAttribute('data-offline')).toBe(true)
  })

  it('leaves a recording mic able to stop and marks an idle one offline', () => {
    const mic = (recording: boolean, label: string) => (
      <MicButton voiceHoldMode={false} voiceRecording={recording} micIsModeSwitch={false} transcribeInFlight={false} micHeldElsewhere={false} micBlocked={false}
        toggleVoiceMode={vi.fn()} onVoiceToggle={vi.fn()} onVoicePrewarm={undefined} disabled={false} optimizing={false} micLabel={label} />
    )
    const { store } = renderWithProviders(<>{mic(true, 'Stop')}{mic(false, 'Dictate')}</>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    expect(screen.getByLabelText('Stop').hasAttribute('data-offline')).toBe(false)
    expect(screen.getByLabelText('Dictate').hasAttribute('data-offline')).toBe(true)
  })

  it('renders a held card with no dashboard store, as an App SDK embed does', () => {
    render(<OfflineInert><p>Which order?</p></OfflineInert>)
    expect(screen.getByText('Which order?')).toBeTruthy()
  })

  it('dims only the controls of a held card, so its text keeps full contrast', () => {
    const { store } = renderWithProviders(<OfflineInert><p>Which order?</p><button>Ship it</button></OfflineInert>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const held = screen.getByText('Which order?').parentElement as HTMLElement
    expect(held.className).not.toMatch(/(^|\s)opacity-\d/)
    expect(held.className).toContain('[&_:is(button,input,textarea,select):not([data-offline-local])]:opacity-60')
  })

  it('marks the refused controls of a held card and leaves its local ones available', () => {
    const { store } = renderWithProviders(<OfflineInert><p>Which order?</p><button>Ship it</button><button data-offline-local="">Next</button></OfflineInert>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    expect(screen.getByText('Which order?').closest('[aria-disabled]')).toBeNull()
    expect(screen.getByText('Ship it').getAttribute('aria-disabled')).toBe('true')
    expect(screen.getByText('Next').hasAttribute('aria-disabled')).toBe(false)
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.getByText('Ship it').hasAttribute('aria-disabled')).toBe(false)
  })

  it('refuses a double-click inside a held card', () => {
    const onDouble = vi.fn()
    const { store } = renderWithProviders(<><OfflineWatcher /><OfflineInert><button onDoubleClick={onDouble}>Option</button></OfflineInert></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    fireEvent.doubleClick(screen.getByText('Option'))
    expect(onDouble).not.toHaveBeenCalled()
  })

  it('holds a pinned ask\'s choices offline and keeps its text readable', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const pinned: WaitingOnYouAsk = {
      key: 'scope-override', ask_id: 'wy-0000000000000001', title: 'Post the override', detail: '',
      options: [{ label: 'I posted it', description: '' }], ts: 1795550000,
    }
    const { store } = renderWithProviders(<><OfflineWatcher /><WaitingOnYouStack slotKey="s1" asks={[pinned]} agent="kirocrew" /></>)
    act(() => { store.dispatch(sseConnected()) })
    const option = await screen.findByTestId('waiting-on-you-option', {}, { timeout: 5000 })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(option.getAttribute('aria-disabled')).toBe('true')
    expect(screen.getByTestId('waiting-on-you-dismiss').getAttribute('aria-disabled')).toBe('true')
    expect(screen.getByText('Post the override')).toBeTruthy()
    expect(screen.getAllByText('Answer when back online')).toHaveLength(1)
  })
})
