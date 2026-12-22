/**
 * Module state in src/utils starts fresh in every test.
 *
 * Each pair runs in order: the first test leaves state through the module's own API,
 * the second reads it back through the same API and expects what the module holds
 * when it loads. integration/setup.ts runs every reset the modules register with
 * `moduleStateReset` before each test, so the second test passes only when the module
 * registered one.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { appWatchedSlots, createAppSlotPush } from './appSlotPush'
import { announceCommentsChanged } from './artifactCommentsSync'
import { isArtifactEditing, setArtifactEditing } from './artifactEditGuard'
import { configScanBudgetExhausted, drainConfigScanBudget, getAutolinkRules, registerAutolinkRules } from './autolinkRules'
import { composerExplainsViewportChange, markComposerResize } from './composerResize'
import { highlightAsync } from './highlightClient'
import { getImageDims, rememberImageDims } from './imageDims'
import { setInternalNavHandler, wouldOpenInternalLink } from './internalNav'
import { beginPanelSlide, slideHeld } from './panelSlide'
import { PREVIEW_WEBHOOKS, setPreviewFlag, setPreviewFlagPersister } from './previewFlags'
import { registerSourceProvider, sourceProviderDescriptor, type SourceProviderDescriptor } from './pullRequestLinks'
import { claimScrollOwnership } from './searchScroll'
import { recordSlotSuccession, resolveSlotSuccession } from './slotSuccession'
import { holdSlotUploadFailure, takeSlotUploadFailure } from './slotUploadFailures'
import { holdSlotUploadHint, takeSlotUploadHint } from './slotUploadHints'
import { skipFocusOnNextShow, willSkipFocusOnShow } from './terminalQuietShow'
import { getTerminalWs, isTerminalEnabled, registerTerminalWs, setTerminalEnabledFlag } from './terminalRegistry'
import { getExperienceChoice, saveExperienceChoice } from './themeConsent'

const LOAD_STATE = 'the next test in the file starts from the state the module loads with'

describe('appSlotPush', () => {
  it('a test watches a slot and never stops', () => {
    createAppSlotPush('probe-app').watch('probe-slot', { onChange: () => {}, onConnection: () => {} })
    expect(appWatchedSlots()).toEqual(['probe-slot'])
  })
  it(LOAD_STATE, () => {
    expect(appWatchedSlots()).toEqual([])
  })
})

describe('artifactCommentsSync', () => {
  const opened: string[] = []
  class FakeChannel {
    onmessage: unknown = null
    constructor(name: string) { opened.push(name) }
    postMessage(): void {}
    close(): void {}
  }
  afterEach(() => { vi.unstubAllGlobals() })
  it('a test opens the sync channel', () => {
    vi.stubGlobal('BroadcastChannel', FakeChannel)
    const before = opened.length
    announceCommentsChanged('notes')
    expect(opened).toHaveLength(before + 1)
  })
  it(LOAD_STATE, () => {
    vi.stubGlobal('BroadcastChannel', FakeChannel)
    const before = opened.length
    announceCommentsChanged('notes')
    expect(opened).toHaveLength(before + 1)
  })
})

describe('artifactEditGuard', () => {
  it('a test opens an edit buffer it never closes', () => {
    setArtifactEditing('notes', true)
    expect(isArtifactEditing('notes')).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(isArtifactEditing('notes')).toBe(false)
  })
})

describe('autolinkRules', () => {
  it('a test registers a rule and spends the scan budget', () => {
    registerAutolinkRules([{ id: 'ticket', pattern: /\bTK-\d+\b/g, href: 'https://tickets.example.com/{match}' }])
    drainConfigScanBudget(1000)
    expect(getAutolinkRules()).toHaveLength(1)
    expect(configScanBudgetExhausted()).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(getAutolinkRules()).toEqual([])
    expect(configScanBudgetExhausted()).toBe(false)
  })
})

describe('composerResize', () => {
  it('a test marks a composer resize', () => {
    markComposerResize(1000)
    expect(composerExplainsViewportChange(1000)).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(composerExplainsViewportChange(1000)).toBe(false)
  })
})

describe('highlightClient', () => {
  afterEach(() => { vi.unstubAllGlobals() })
  it('a test runs where the worker cannot start', async () => {
    vi.stubGlobal('Worker', class { constructor() { throw new Error('blocked') } })
    await expect(highlightAsync('const a = 1', 'js')).resolves.toBe('')
  })
  it(LOAD_STATE, async () => {
    const started: unknown[] = []
    class FakeWorker {
      onmessage: ((e: { data: { id: number; html: string } }) => void) | null = null
      constructor() { started.push(this) }
      postMessage(msg: { id: number }): void { this.onmessage?.({ data: { id: msg.id, html: '' } }) }
      terminate(): void {}
    }
    vi.stubGlobal('Worker', FakeWorker)
    await expect(highlightAsync('const a = 1', 'js')).resolves.toBe('')
    expect(started).toHaveLength(1)
  })
})

describe('imageDims', () => {
  it('a test learns an image size before it is written to storage', () => {
    rememberImageDims('images/probe.png', 10, 20)
    expect(getImageDims('images/probe.png')).toEqual({ w: 10, h: 20 })
  })
  it(LOAD_STATE, () => {
    expect(getImageDims('images/probe.png')).toBeUndefined()
  })
})

describe('internalNav', () => {
  const HREF = 'https://crew.example.com/sessions'
  it('a test installs a navigator and never uninstalls it', () => {
    setInternalNavHandler({ origins: ['https://crew.example.com'], open: () => {} })
    expect(wouldOpenInternalLink(HREF)).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(wouldOpenInternalLink(HREF)).toBe(false)
  })
})

describe('panelSlide', () => {
  it('a test begins a slide it never ends', () => {
    beginPanelSlide()
    expect(slideHeld()).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(slideHeld()).toBe(false)
    expect(document.documentElement.hasAttribute('data-panel-sliding')).toBe(false)
  })
})

describe('previewFlags', () => {
  const persisted: string[] = []
  it('a test installs a persister and never removes it', () => {
    setPreviewFlagPersister((flag) => { persisted.push(flag) })
  })
  it(LOAD_STATE, () => {
    const before = persisted.length
    expect(setPreviewFlag(PREVIEW_WEBHOOKS, true)).toBe(true)
    expect(persisted).toHaveLength(before)
  })
})

describe('pullRequestLinks', () => {
  const probe: SourceProviderDescriptor = {
    id: 'probe',
    displayName: 'Probe Review',
    parse: () => null,
    chipLabel: (link) => `PR-${link.number}`,
    refLabel: (n) => `PR-${n}`,
    capabilities: { checks: false, mergeState: false, resolveThreads: false, comment: false },
  }
  it('a test registers a source provider', () => {
    registerSourceProvider(probe)
    expect(sourceProviderDescriptor('probe')).toBe(probe)
  })
  it(LOAD_STATE, () => {
    expect(sourceProviderDescriptor('probe')).toBeUndefined()
  })
})

describe('searchScroll', () => {
  const superseded: string[] = []
  it('a test claims the scroller and never releases it', () => {
    claimScrollOwnership(() => { superseded.push('earlier test') })
  })
  it(LOAD_STATE, () => {
    const release = claimScrollOwnership(() => {})
    release()
    expect(superseded).toEqual([])
  })
})

describe('slotSuccession', () => {
  it('a test records a replaced slot', () => {
    recordSlotSuccession('probe-old', 'probe-new')
    expect(resolveSlotSuccession('probe-old')).toBe('probe-new')
  })
  it(LOAD_STATE, () => {
    expect(resolveSlotSuccession('probe-old')).toBe('probe-old')
  })
})

describe('slotUploadFailures', () => {
  it('a test holds an upload failure nobody takes', () => {
    holdSlotUploadFailure('probe-slot', 'Upload failed')
  })
  it(LOAD_STATE, () => {
    expect(takeSlotUploadFailure('probe-slot')).toBe('')
  })
})

describe('slotUploadHints', () => {
  it('a test holds a size refusal nobody takes', () => {
    holdSlotUploadHint('probe-slot', { message: 'Too large', offer: null })
  })
  it(LOAD_STATE, () => {
    expect(takeSlotUploadHint('probe-slot')).toBeUndefined()
  })
})

describe('terminalQuietShow', () => {
  it('a test marks a terminal it never shows', () => {
    skipFocusOnNextShow('probe-term')
    expect(willSkipFocusOnShow('probe-term')).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(willSkipFocusOnShow('probe-term')).toBe(false)
  })
})

describe('terminalRegistry', () => {
  it('a test turns the terminal on and registers a socket', () => {
    setTerminalEnabledFlag(true)
    registerTerminalWs('probe-term', { readyState: WebSocket.OPEN } as unknown as WebSocket)
    expect(isTerminalEnabled()).toBe(true)
    expect(getTerminalWs('probe-term')).not.toBeNull()
  })
  it(LOAD_STATE, () => {
    expect(isTerminalEnabled()).toBe(false)
    expect(getTerminalWs('probe-term')).toBeNull()
  })
})

describe('themeConsent', () => {
  it('a test keeps a choice storage refused', () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('denied', 'SecurityError') })
    expect(saveExperienceChoice('probe-theme', { sounds: true }, null)).toBe(false)
    expect(getExperienceChoice('probe-theme')).toEqual({ sounds: true, overlays: false, persona: false })
  })
  it(LOAD_STATE, () => {
    expect(getExperienceChoice('probe-theme')).toBeNull()
  })
})
