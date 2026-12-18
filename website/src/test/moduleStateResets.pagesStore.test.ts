/**
 * Module state in pages/, pierre/, providers/, selectionActions/ and store/ starts
 * fresh in every test.
 *
 * Each pair runs in order: the first test leaves state through the module's own API,
 * and the second reads it back and expects what the module holds when it loads. The
 * second passes only because the module registers its reset with
 * `registerModuleStateReset`, which integration/setup.ts runs before each test.
 */
import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

import { requestCrewPanelList, takeCrewPanelView } from '../pages/chat/command-center/crewPanelView'
import { consumeComposerRelease, releaseComposerForKeyboardSwitch } from '../pages/chat/composerFocus'
import { recordedVerdict, rememberVerdict } from '../pages/chat/decisionRecord'
import { getDocumentPanelTabs, registerDocumentPanelTabs } from '../pages/chat/documentPanelTabRegistry'
import { claimDashboardOnLoad } from '../pages/members/dashboardOnLoad'
import { getFeaturePreviewRows, registerFeaturePreviewRows } from '../pages/settings/featurePreviewRows'
import { _diffCacheChars, computePairPatch } from '../pierre/diffOffThread'
import { noteKiroAccount } from '../providers/adapters/acp'
import {
  markModelsAuthRequired,
  markModelsCold,
  markModelsDegraded,
  modelListRefetchInterval,
  modelsAuthRequired,
  modelsDegraded,
} from '../providers/modelListHealth'
import {
  openSelectionMenu,
  setSelectionActionsAvailable,
  useSelectionActionsAvailable,
  useSelectionLayerState,
} from '../selectionActions/selectionActionStore'
import {
  beginSideQueueEdit,
  noteSideQueueDroppedByClose,
  readSideSteerSubmittedText,
  recordSideSteerSubmittedText,
  setSideQueueEditDraft,
  takeSideQueueEditForClose,
  takeSideSteerDroppedByClose,
} from '../store/chatSlice'
import { armBootNotificationsFallback, markBootNotificationsFetched } from '../store/notificationsSlice'

describe('pages/chat/command-center/crewPanelView', () => {
  it('a test asks the Board for its Workers list', () => {
    requestCrewPanelList('probe-root')
  })

  it('the next test finds no request waiting', () => {
    expect(takeCrewPanelView('probe-root')).toBeUndefined()
  })
})

describe('pages/chat/composerFocus', () => {
  it('a test arms the keyboard-switch release', () => {
    releaseComposerForKeyboardSwitch()
  })

  it('the next test finds the release unarmed', () => {
    expect(consumeComposerRelease()).toBe(false)
  })
})

describe('pages/chat/decisionRecord', () => {
  it('a test presses a thumb', () => {
    rememberVerdict('probe-turn', 'jev', 'right')
    expect(recordedVerdict('probe-turn', 'jev')).toBe('right')
  })

  it('the next test finds no answer', () => {
    expect(recordedVerdict('probe-turn', 'jev')).toBeNull()
  })
})

describe('pages/chat/documentPanelTabRegistry', () => {
  it('a test registers a document tab', () => {
    registerDocumentPanelTabs([{ id: 'probe-tab', label: () => 'Probe', component: () => null }])
    expect(getDocumentPanelTabs().some((t) => t.id === 'probe-tab')).toBe(true)
  })

  it('the next test finds no such tab', () => {
    expect(getDocumentPanelTabs().some((t) => t.id === 'probe-tab')).toBe(false)
  })
})

describe('pages/members/dashboardOnLoad', () => {
  it('a test opens a crewmate on the Dashboard tab', () => {
    expect(claimDashboardOnLoad('probe-member', 'probe-slot')).toBe(true)
  })

  it('the next test claims the crewmate as on a fresh load', () => {
    expect(claimDashboardOnLoad('probe-member', 'probe-slot')).toBe(true)
  })
})

describe('pages/settings/featurePreviewRows', () => {
  it('a test registers a Feature Preview row', () => {
    registerFeaturePreviewRows([{ id: 'probe-row', component: () => null }])
    expect(getFeaturePreviewRows().some((r) => r.id === 'probe-row')).toBe(true)
  })

  it('the next test finds no such row', () => {
    expect(getFeaturePreviewRows().some((r) => r.id === 'probe-row')).toBe(false)
  })
})

describe('pierre/diffOffThread', () => {
  /** Answers every request with one patch, as the diff worker does. */
  class AnsweringWorker {
    onmessage: ((e: { data: unknown }) => void) | null = null
    onerror: (() => void) | null = null
    postMessage(req: { id: number }): void {
      queueMicrotask(() => this.onmessage?.({ data: { id: req.id, ok: true, patch: 'probe-patch' } }))
    }
    terminate(): void {}
  }

  it('a test caches a computed diff', async () => {
    vi.stubGlobal('Worker', AnsweringWorker)
    try {
      await computePairPatch({ name: 'a.ts', contents: 'one\n' }, { name: 'a.ts', contents: 'two\n' })
    } finally {
      vi.unstubAllGlobals()
    }
    expect(_diffCacheChars()).toBeGreaterThan(0)
  })

  it('the next test starts with an empty cache', () => {
    expect(_diffCacheChars()).toBe(0)
  })
})

describe('providers/adapters/acp', () => {
  it('a test hears the signed-in account', () => {
    noteKiroAccount('probe-account-a')
  })

  it('the next test hears its first account as a fresh page does', () => {
    expect(noteKiroAccount('probe-account-b')).toBe(false)
  })
})

describe('providers/modelListHealth', () => {
  it('a test marks a provider degraded, signed out and cold', () => {
    markModelsDegraded('probe-provider', true, 'probe reason')
    markModelsAuthRequired('probe-provider', true)
    markModelsCold('probe-cold', true)
  })

  it('the next test sees a healthy provider', () => {
    expect(modelsDegraded('probe-provider')).toBe(false)
    expect(modelsAuthRequired('probe-provider')).toBe(false)
    expect(modelListRefetchInterval({ queryKey: ['available-models', 'probe-cold'] })).toBe(false)
  })
})

describe('selectionActions/selectionActionStore', () => {
  it('a test opens the apps menu and offers app actions', () => {
    openSelectionMenu('chat', 'probe text', document.body.getBoundingClientRect())
    setSelectionActionsAvailable(true)
  })

  it('the next test finds nothing open and no app action offered', () => {
    expect(renderHook(() => useSelectionLayerState()).result.current.kind).toBe('none')
    expect(renderHook(() => useSelectionActionsAvailable()).result.current).toBe(false)
  })
})

describe('store/chatSlice Side Chat records', () => {
  it('a test records a steer, a dropped card and a queue edit', () => {
    recordSideSteerSubmittedText('probe-slot', 'probe-steer', 'probe text')
    noteSideQueueDroppedByClose('probe-slot', [{ queueId: 'probe-queue', steerId: 'probe-steer' }])
    setSideQueueEditDraft('probe-slot', 'probe-queue', 'probe draft')
    beginSideQueueEdit('probe-slot', 'probe-edit', 'probe edit')
  })

  it('the next test finds none of them', () => {
    expect(readSideSteerSubmittedText('probe-slot', 'probe-steer')).toBeUndefined()
    expect(takeSideSteerDroppedByClose('probe-slot', 'probe-steer')).toBe(false)
    expect(takeSideQueueEditForClose('probe-slot', 'probe-queue')).toBeUndefined()
    expect(takeSideQueueEditForClose('probe-slot', 'probe-edit')).toBeUndefined()
  })
})

describe('store/notificationsSlice', () => {
  it('a test marks the boot fetch done', () => {
    markBootNotificationsFetched()
  })

  it('the next test runs the no-socket fallback', () => {
    vi.useFakeTimers()
    try {
      const run = vi.fn()
      const disarm = armBootNotificationsFallback(run, 10)
      vi.advanceTimersByTime(10)
      disarm()
      expect(run).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })
})
