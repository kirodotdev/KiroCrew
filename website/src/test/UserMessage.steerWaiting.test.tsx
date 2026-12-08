import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import UserMessage from '../pages/chat/UserMessage'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import type { RootState } from '../store'

// A mid-turn message the running turn has not confirmed draws a pulsing row.
// While it is pending, the row's label says what the turn is waiting for.

const SLOT = 'slot-a'
const renderContent = (content: string) => <span data-testid="content">{content}</span>
const pending = { steer: true, steerState: 'written', mid: 'm-1' }

type Chat = RootState['chat']
type Setup = {
  state?: Chat['slotState']
  messages?: unknown[]
  toolLog?: unknown[]
  question?: boolean
}

function storeWith({ state = 'streaming', messages = [], toolLog = [], question = false }: Setup) {
  const base = chatReducer(undefined, { type: '@@init' })
  return configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer },
    preloadedState: {
      chat: {
        ...base,
        activeSlot: SLOT,
        slotRunning: true,
        slotState: state,
        messages: messages as Chat['messages'],
        toolLog: toolLog as Chat['toolLog'],
        pendingQuestions: question ? { [SLOT]: { slot: SLOT, questions: [{ question: 'Which fleet?', options: [{ label: 'blue' }] }] } } : {},
      },
    } as unknown as Partial<RootState>,
  })
}

const call = (id: string, output?: string) => ({ type: 'tool', tool_call_id: id, name: 'shell', ...(output === undefined ? {} : { output }) })
const userRow = { role: 'user', content: 'start the job' }
const approvalCard = { role: 'permission', content: '', meta: { approval_id: 'a-1' } }

function renderRow(setup: Setup | null, props: Partial<Parameters<typeof UserMessage>[0]> = {}, meta: Record<string, unknown> = pending) {
  const row = <UserMessage content="use the blue fleet" meta={meta} renderContent={renderContent} slotRunning slotKey={SLOT} {...props} />
  return render(setup ? <Provider store={storeWith(setup)}>{row}</Provider> : row)
}

const label = () => screen.getByTestId('steer-pending-status').textContent?.trim()

describe('what a pending mid-turn message is waiting for', () => {
  it('says it waits for the person while an approval card is open', () => {
    renderRow({ messages: [userRow, approvalCard], state: 'streaming' })
    expect(label()).toBe('Waiting for your answer')
  })

  it('says it waits for the person while a question card is open', () => {
    renderRow({ messages: [userRow], question: true })
    expect(label()).toBe('Waiting for your answer')
  })

  it('says it waits for the compaction while the context compacts', () => {
    renderRow({ messages: [userRow], state: 'compacting' })
    expect(label()).toBe('Waiting for the compaction to finish')
  })

  it('says it waits for the running step while a tool call has not returned', () => {
    renderRow({ messages: [userRow], state: 'tool_running', toolLog: [call('t1', 'done'), call('t2')] })
    expect(label()).toBe('Waiting for the running step to finish')
  })

  it('says it waits for the running step when the tool log is still empty', () => {
    renderRow({ messages: [userRow], state: 'tool_running' })
    expect(label()).toBe('Waiting for the running step to finish')
  })

  it('keeps "Steering…" once every tool call has returned', () => {
    renderRow({ messages: [userRow], state: 'tool_running', toolLog: [call('t1', 'done')] })
    expect(label()).toBe('Steering…')
  })

  it('keeps "Steering…" while the turn only streams', () => {
    renderRow({ messages: [userRow], state: 'streaming' })
    expect(label()).toBe('Steering…')
  })

  it('names the person first, then the compaction, then the step', () => {
    renderRow({ messages: [userRow, approvalCard], state: 'compacting', toolLog: [call('t1')] })
    expect(label()).toBe('Waiting for your answer')
  })

  it('names the compaction before a step that never returned', () => {
    renderRow({ messages: [userRow], state: 'compacting', toolLog: [call('t1')] })
    expect(label()).toBe('Waiting for the compaction to finish')
  })

  it('reads the slot a pane host passes without a slotKey', () => {
    renderRow({ messages: [userRow], state: 'tool_running', toolLog: [call('t1')] }, { slotKey: undefined, steerSlot: SLOT })
    expect(label()).toBe('Waiting for the running step to finish')
  })

  it('keeps the explainer tip beside the label', () => {
    renderRow({ messages: [userRow], state: 'compacting' })
    expect(screen.getByRole('button', { name: 'More information' })).toBeTruthy()
  })

  it('draws no row on a surface that hides the steer badge', () => {
    renderRow({ messages: [userRow], state: 'compacting' }, { hideSteerBadge: true })
    expect(screen.queryByTestId('steer-pending-status')).toBeNull()
  })

  it('draws no row once the turn read the message', () => {
    renderRow({ messages: [userRow], state: 'compacting' }, {}, { ...pending, steerState: 'consumed' })
    expect(screen.queryByTestId('steer-pending-status')).toBeNull()
  })

  it('draws no row when the turn is no longer running', () => {
    renderRow({ messages: [userRow], state: 'compacting' }, { slotRunning: false })
    expect(screen.queryByTestId('steer-pending-status')).toBeNull()
  })

  it('falls back to "Steering…" without a store or a slot', () => {
    renderRow(null)
    expect(label()).toBe('Steering…')
    renderRow({ state: 'compacting' }, { slotKey: undefined })
    expect(screen.getAllByTestId('steer-pending-status')[1].textContent?.trim()).toBe('Steering…')
  })
})
