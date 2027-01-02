import { act } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../api/client'
import { useAppSelector } from '../../store'
import { createTestStore, renderHookWithProviders } from '../../test/helpers'
import { updateSlot } from '../../store/dashboardSlice'
import { useActiveSlotState } from './page/activeSlotState'
import {
  __resetTipSurfaceArbitrationForTests,
  claimTipSurface,
} from './tipSurfaceArbitration'

function renderActiveSlot(store: ReturnType<typeof createTestStore>) {
  return renderHookWithProviders(() => {
    const activeSlot = useAppSelector(state => state.chat.activeSlot)
    return useActiveSlotState({
      activeSlot,
      navigate: vi.fn(),
      searchParams: new URLSearchParams(),
    })
  }, { store })
}

function storeFor(row: {
  key: string
  running: boolean
  turn_gen?: string
  turn?: number
  incarnation?: string
}, chat: { running: boolean; loading?: boolean }) {
  const base = createTestStore().getState()
  return createTestStore({
    dashboard: {
      ...base.dashboard,
      slotsLoaded: true,
      slots: [{ title: 'Test slot', messages: 1, ...row }] as never,
    },
    chat: {
      ...base.chat,
      activeSlot: row.key,
      slotRunning: chat.running,
      slotLoading: chat.loading ?? false,
      slotSwitchTarget: chat.loading ? row.key : null,
    },
  })
}

describe('active slot tip surface wiring', () => {
  beforeEach(() => {
    __resetTipSurfaceArbitrationForTests()
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({
      enabled_config: true,
      opted_out: false,
      cadence_hours: 6,
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    __resetTipSurfaceArbitrationForTests()
  })

  it('keeps chat-only optimistic running closed', () => {
    const rendered = renderActiveSlot(storeFor(
      { key: 'optimistic', running: false, incarnation: 'incarnation-a' },
      { running: true },
    ))

    expect(rendered.result.current.tipTurnId).toBeNull()
    rendered.unmount()
  })

  it('gives a dashboard-confirmed identity-less run one shared claim', () => {
    const rendered = renderActiveSlot(storeFor(
      { key: 'identity-less', running: true, incarnation: 'incarnation-a' },
      { running: true },
    ))

    const scope = rendered.result.current.tipTurnId
    expect(scope).not.toBeNull()
    expect(claimTipSurface(scope)).toBe(true)
    expect(claimTipSurface(scope)).toBe(false)
    rendered.unmount()
  })

  it('uses a concrete dashboard turn as the shared scope', () => {
    const rendered = renderActiveSlot(storeFor(
      {
        key: 'concrete',
        running: true,
        turn_gen: 'generation-a',
        turn: 8,
        incarnation: 'incarnation-a',
      },
      { running: true },
    ))

    const scope = rendered.result.current.tipTurnId
    expect(scope).not.toBeNull()
    expect(claimTipSurface(scope)).toBe(true)
    expect(claimTipSurface(scope)).toBe(false)
    rendered.unmount()
  })

  it('keeps a partial then complete dashboard identity in one consumed scope', () => {
    const store = storeFor(
      {
        key: 'partial-identity',
        running: true,
        turn: 8,
        incarnation: 'incarnation-a',
      },
      { running: true },
    )
    const rendered = renderActiveSlot(store)
    const fallback = rendered.result.current.tipTurnId
    expect(fallback).not.toBeNull()
    expect(claimTipSurface(fallback)).toBe(true)

    act(() => {
      store.dispatch(updateSlot({
        key: 'partial-identity',
        turn: 8,
        turn_gen: 'generation-a',
      }))
    })

    expect(rendered.result.current.tipTurnId).toBe(fallback)
    expect(claimTipSurface(rendered.result.current.tipTurnId)).toBe(false)
    rendered.unmount()
  })

  it('keeps a provisional slot switch closed', () => {
    const rendered = renderActiveSlot(storeFor(
      {
        key: 'provisional',
        running: true,
        turn_gen: 'generation-a',
        turn: 8,
        incarnation: 'incarnation-a',
      },
      { running: true, loading: true },
    ))

    expect(rendered.result.current.tipTurnId).toBeNull()
    rendered.unmount()
  })
})
