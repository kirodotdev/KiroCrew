/**
 * Module state in src/lib and the link preview, message action and monitoring layers
 * starts fresh in every test.
 *
 * Each pair runs in order: the first test leaves state through the module's own API,
 * the second reads it back through the same API and expects what the module holds
 * when it loads. integration/setup.ts runs every reset the modules register with
 * `moduleStateReset` before each test, so the second test passes only when the module
 * registered one.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { askAppConfirm, registerAppConfirmHost } from './appConfirm'
import { beginArtifactWrite, hasPendingArtifactWrite } from './artifactWrites'
import { consumeJustCreatedBlank, markJustCreatedBlank } from './blankHandoff'
import { crewModeCatalogKnown, setCrewModeCatalog } from './crewMode'
import { gatewayRestartPendingMs, noteGatewayRestart } from './gatewayRestart'
import { holdChatTranscriptMount, isChatTranscriptMounted } from './mountedChatTranscript'
import { getMountedMemberThreadSlot, setMountedMemberThreadSlot } from './mountedMemberThread'
import { lastInputIsPointer } from './quietFocusReturn'
import { stageSlotSwitchTarget, stagedSlotSwitchTarget } from './slotSwitch'
import { getSplitPaneFocus, setSplitPaneFocus } from './splitPaneFocus'
import { holdStreamingFlushes, streamingFlushHoldMs } from './streamHold'
import { viewedSubagentSlots, viewSubagentSlots } from './subagentReplayScope'
import { resolveLinkPreviews, servedLinkPreviewClaims, setServedLinkPreviews } from '../linkPreview/linkPreviewRegistry'
import { getMessageActionsLoadError, setMessageActionsLoadError } from '../messageActions/messageActionRegistry'
import { isKnownMonitorKind, setRuntimeMonitorContract } from '../monitoring/automation'

const LOAD_STATE = 'the next test in the file starts from the state the module loads with'

const ASK = { title: 'Delete?', confirmLabel: 'Delete' }

/** Both tests of a pair read one pinned instant, so the pair does not depend on the real
 *  clock. Faking `performance` too freezes `performance.now()`, which `streamHold` reads. */
function pinClock(): void {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date', 'performance'] })
    vi.setSystemTime(new Date('2026-12-01T12:00:00Z'))
  })
  afterEach(() => { vi.useRealTimers() })
}

describe('appConfirm', () => {
  it('a test registers a confirm host', async () => {
    registerAppConfirmHost(async () => true)
    await expect(askAppConfirm(ASK)).resolves.toBe(true)
  })
  it(LOAD_STATE, async () => {
    await expect(askAppConfirm(ASK)).resolves.toBe(false)
  })
})

describe('artifactWrites', () => {
  it('a test begins a write it never ends', () => {
    beginArtifactWrite('notes')
    expect(hasPendingArtifactWrite('notes')).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(hasPendingArtifactWrite('notes')).toBe(false)
  })
})

describe('blankHandoff', () => {
  it('a test marks a blank artifact it never consumes', () => {
    markJustCreatedBlank('draft', 'Untitled')
  })
  it(LOAD_STATE, () => {
    expect(consumeJustCreatedBlank('draft')).toBeNull()
  })
})

describe('crewMode', () => {
  it('a test lands an agent catalog', () => {
    setCrewModeCatalog('conductor', ['conductor'])
    expect(crewModeCatalogKnown()).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(crewModeCatalogKnown()).toBe(false)
  })
})

describe('gatewayRestart', () => {
  pinClock()
  it('a test notes a restart', () => {
    noteGatewayRestart()
    expect(gatewayRestartPendingMs()).toBeGreaterThan(0)
  })
  it(LOAD_STATE, () => {
    expect(gatewayRestartPendingMs()).toBe(0)
  })
})

describe('mountedChatTranscript', () => {
  it('a test holds the transcript mount and never releases it', () => {
    holdChatTranscriptMount()
    expect(isChatTranscriptMounted()).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(isChatTranscriptMounted()).toBe(false)
  })
})

describe('mountedMemberThread', () => {
  it('a test mounts a member thread', () => {
    setMountedMemberThreadSlot('member-1')
    expect(getMountedMemberThreadSlot()).toBe('member-1')
  })
  it(LOAD_STATE, () => {
    expect(getMountedMemberThreadSlot()).toBeNull()
  })
})

describe('quietFocusReturn', () => {
  it('a test records a pointer press', () => {
    window.dispatchEvent(new Event('pointerdown'))
    expect(lastInputIsPointer()).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(lastInputIsPointer()).toBe(false)
  })
})

describe('slotSwitch', () => {
  it('a test stages a switch that never goes on the wire', () => {
    stageSlotSwitchTarget('model', 'chat-1', 'model-b')
    expect(stagedSlotSwitchTarget('model', 'chat-1')).toBe('model-b')
  })
  it(LOAD_STATE, () => {
    expect(stagedSlotSwitchTarget('model', 'chat-1')).toBeNull()
  })
})

describe('splitPaneFocus', () => {
  it('a test reports a pane focus and never ends it', () => {
    setSplitPaneFocus('chat-1')
    expect(getSplitPaneFocus()).toBe('chat-1')
  })
  it(LOAD_STATE, () => {
    expect(getSplitPaneFocus()).toBeUndefined()
  })
})

describe('streamHold', () => {
  pinClock()
  it('a test holds the streaming flushes', () => {
    holdStreamingFlushes(1_000)
    expect(streamingFlushHoldMs()).toBeGreaterThan(0)
  })
  it(LOAD_STATE, () => {
    expect(streamingFlushHoldMs()).toBe(0)
  })
})

describe('subagentReplayScope', () => {
  it('a test registers a view it never releases', () => {
    viewSubagentSlots(['chat-1'])
    expect(viewedSubagentSlots()).toEqual(['chat-1'])
  })
  it(LOAD_STATE, () => {
    expect(viewedSubagentSlots()).toEqual([])
  })
})

describe('linkPreviewRegistry', () => {
  const href = 'https://phone.example.com/p/1'
  it('a test serves a provider', () => {
    setServedLinkPreviews(resolveLinkPreviews([{
      name: 'cards-app',
      enabled: true,
      manifest: { contributes: { linkPreviews: [{ id: 'cards', entry: 'dist/lp.mjs', hosts: ['phone.example.com'] }] } },
    }]))
    expect(servedLinkPreviewClaims(href)).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(servedLinkPreviewClaims(href)).toBe(false)
  })
})

describe('messageActionRegistry', () => {
  const retry = () => {}
  it('a test records a failed app list load', () => {
    setMessageActionsLoadError(retry)
    expect(getMessageActionsLoadError()).toBe(retry)
  })
  it(LOAD_STATE, () => {
    expect(getMessageActionsLoadError()).toBeNull()
  })
})

describe('monitoring/automation', () => {
  it('a test installs a runtime monitor contract', () => {
    expect(setRuntimeMonitorContract({ pullRequestMonitorKinds: ['contributed-kind'] })).toBe(true)
    expect(isKnownMonitorKind('contributed-kind')).toBe(true)
  })
  it(LOAD_STATE, () => {
    expect(isKnownMonitorKind('contributed-kind')).toBe(false)
  })
})
