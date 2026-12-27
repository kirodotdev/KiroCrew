/**
 * Module state in components/milestones, components/ui, dev/, guide/, hooks/, i18n/
 * and feedbackTracker.ts starts fresh in every test (#45465).
 *
 * Each pair runs in order: the first test leaves state through the module's own API,
 * and the second reads it back and expects what the module holds when it loads. The
 * second passes only because the module registers its reset with
 * `registerModuleStateReset`, which integration/setup.ts runs before each test.
 */
import { describe, expect, it } from 'vitest'
import { renderHook } from '@testing-library/react'

import { inspectorOn, setInspectorEnabled } from '../dev/scrollInspector'
import { recordSlotRead, slotReadCounts } from '../dev/slotReadCounts'
import { feedbackTracker, setFeedbackTracker } from '../feedbackTracker'
import { predicateState, reportPredicate } from '../guide/guidePredicates'
import { reportScope, scopeOpen } from '../guide/liveRegistry'
import { probeTargets, registerProbeTarget } from '../guide/probeRegistry'
import { loadChatCompleteNotify, setChatCompleteHostReader } from '../hooks/chatCompleteNotify'
import { editionPanelTabDescriptors, registerPanelTabs } from '../hooks/panelTabRegistry'
import { sendActivity, setSharedCrewSender } from '../hooks/sharedCrew/sharedCrewSocket'
import { activeThemeSoundTriggers, publishThemeSoundTriggers } from '../hooks/themeSound'
import { isTerminalErrorRow, noteTurnErrorRow, takeTurnErrored } from '../hooks/turnError'
import { frameInputs } from '../hooks/useFrameLinkBridge'
import { setSidePanelDock, useSidePanelDock } from '../hooks/useSidePanelDock'
import { getRegisteredThemes, registerTheme } from '../hooks/useTheme'

const EDITION_PROMPT = 'File it on the edition tracker.'

describe('feedbackTracker', () => {
  it('a test reads the feedback tracker', () => {
    expect(feedbackTracker().prompt).not.toBe(EDITION_PROMPT)
  })

  it('the next test can still set it before its first read', () => {
    expect(() => setFeedbackTracker({ prompt: EDITION_PROMPT })).not.toThrow()
    expect(feedbackTracker().prompt).toBe(EDITION_PROMPT)
  })
})

describe('guide/liveRegistry', () => {
  it('a test reports a guide scope open', () => {
    reportScope('hooks-guide-scope', Symbol('owner'), true)
    expect(scopeOpen('hooks-guide-scope')).toBe(true)
  })

  it('the next test knows nothing about that scope', () => {
    expect(scopeOpen('hooks-guide-scope')).toBeNull()
  })
})

describe('guide/guidePredicates', () => {
  it('a test reports a predicate met', () => {
    reportPredicate('has_open_sessions', Symbol('owner'), true)
    expect(predicateState('has_open_sessions')).toBe('met')
  })

  it('the next test knows nothing about it', () => {
    expect(predicateState('has_open_sessions')).toBe('unknown')
  })
})

describe('guide/probeRegistry', () => {
  it('a test registers a probe target', () => {
    registerProbeTarget({ kind: 'popup', trigger: () => null, isOpen: () => false, open: () => () => {} })
    expect(probeTargets()).toHaveLength(1)
  })

  it('the next test finds no probe target', () => {
    expect(probeTargets()).toEqual([])
  })
})

describe('hooks/sharedCrew/sharedCrewSocket', () => {
  it('a test installs the shared-crew sender', () => {
    setSharedCrewSender(() => {})
    expect(sendActivity('dashboard:hooks-guide', 'typing')).toBe(true)
  })

  it('the next test has no sender', () => {
    expect(sendActivity('dashboard:hooks-guide', 'typing')).toBe(false)
  })
})

describe('hooks/chatCompleteNotify', () => {
  it('a test installs a host reader that opts in', () => {
    setChatCompleteHostReader(() => true)
    expect(loadChatCompleteNotify()).toBe(true)
  })

  it('the next test reads the default opt-out', () => {
    expect(loadChatCompleteNotify()).toBe(false)
  })
})

describe('hooks/panelTabRegistry', () => {
  it('a test registers an edition panel tab', () => {
    registerPanelTabs([{ id: 'probe-tab', title: () => 'Probe', menuLabel: () => 'Probe', icon: 'Cloud', component: () => null }])
    expect(editionPanelTabDescriptors().some((d) => d.tabId === 'probe-tab')).toBe(true)
  })

  it('the next test finds no such tab', () => {
    expect(editionPanelTabDescriptors().some((d) => d.tabId === 'probe-tab')).toBe(false)
  })
})

describe('hooks/themeSound', () => {
  it('a test publishes theme sound triggers', () => {
    publishThemeSoundTriggers(['message-received'])
    expect(activeThemeSoundTriggers().has('message-received')).toBe(true)
  })

  it('the next test has no trigger published', () => {
    expect(activeThemeSoundTriggers().size).toBe(0)
  })
})

describe('hooks/turnError', () => {
  it('a test records an errored turn', () => {
    expect(isTerminalErrorRow({ role: 'error' })).toBe(true)
    noteTurnErrorRow('hooks-guide-slot', { role: 'error' })
  })

  it('the next test finds no errored turn', () => {
    expect(takeTurnErrored('hooks-guide-slot')).toBe(false)
  })
})

describe('hooks/useTheme', () => {
  it('a test registers an edition theme', () => {
    registerTheme([{ value: 'hooks-guide-theme', label: 'Hooks guide' }])
    expect(getRegisteredThemes().some(t => t.value === 'hooks-guide-theme')).toBe(true)
  })

  it('the next test finds only the themes registered at load', () => {
    expect(getRegisteredThemes().some(t => t.value === 'hooks-guide-theme')).toBe(false)
  })
})

describe('hooks/useSidePanelDock', () => {
  it('a test docks the side panel at the bottom', () => {
    setSidePanelDock('bottom')
    expect(renderHook(() => useSidePanelDock()).result.current[0]).toBe('bottom')
  })

  it('the next test finds it on the right again', () => {
    expect(renderHook(() => useSidePanelDock()).result.current[0]).toBe('right')
  })
})

describe('hooks/useFrameLinkBridge', () => {
  it('a test records a frame input', () => {
    frameInputs.set(window, 1)
    expect(frameInputs.size).toBe(1)
  })

  it('the next test has no frame input', () => {
    expect(frameInputs.size).toBe(0)
  })
})

describe('dev/slotReadCounts', () => {
  it('a test records a slot read', () => {
    recordSlotRead('hooks-guide-slot')
    expect(slotReadCounts()['hooks-guide-slot']?.reads).toBe(1)
  })

  it('the next test counts no read', () => {
    expect(slotReadCounts()).toEqual({})
  })
})

describe('dev/scrollInspector', () => {
  it('a test turns the scroll inspector on', () => {
    setInspectorEnabled(true)
    expect(inspectorOn()).toBe(true)
  })

  it('the next test finds it off', () => {
    expect(inspectorOn()).toBe(false)
  })
})
