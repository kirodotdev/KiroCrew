/**
 * Covers the localStorage config helpers in pages/chat/ChatSettings.tsx.
 * The module's old default-exported settings popover was deleted with the
 * native <select> sweep — the live UI is ChatPanel/VoicePanel, tested there.
 */

import { describe, it, expect, beforeEach } from 'vitest'
import { loadChatConfig, DEFAULT_MESSAGE_FONT_SIZE, MIN_MESSAGE_FONT_SIZE, MAX_MESSAGE_FONT_SIZE } from '../pages/chat/ChatSettings'

describe('loadChatConfig', () => {
  it.each(['showTimestamps', 'collapseAllSteps', 'simplifiedToolNames'] as const)(
    'reads a stored non-boolean %s as its default, so the live reader gets a primitive',
    (key) => {
      localStorage.setItem('mc-chat-config', JSON.stringify({ [key]: { nested: true } }))
      expect(loadChatConfig()[key]).toBe(true)
    },
  )

  beforeEach(() => { localStorage.removeItem('mc-chat-config') })

  it('defaults sendOnEnter to true', () => {
    expect(loadChatConfig().sendOnEnter).toBe('enter')
  })

  it('respects stored sendOnEnter=false', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ sendOnEnter: false }))
    expect(loadChatConfig().sendOnEnter).toBe('ctrl-enter')
  })

  it('defaults confirmCloseSession to false', () => {
    expect(loadChatConfig().confirmCloseSession).toBe(false)
  })

  // The top-down layout moves the composer and reverses turn order, so a
  // client with no stored config keeps the chronological layout.
  it('leaves the top-down layout off by default', () => {
    expect(loadChatConfig().topDownLayout).toBe(false)
  })

  it('respects a stored top-down opt-in', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ topDownLayout: true }))
    expect(loadChatConfig().topDownLayout).toBe(true)
  })

  it('coerces a non-boolean stored topDownLayout to false', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ topDownLayout: 'true' }))
    expect(loadChatConfig().topDownLayout).toBe(false)
  })

  // Board view is opt-in: a client with no stored config must not inherit it,
  // or a gateway that already holds one tag column puts every fresh client
  // (new user, second browser, synced instance) into board view unasked.
  it('leaves board view off by default', () => {
    expect(loadChatConfig().tagColumnsEnabled).toBe(false)
  })

  it('respects a stored board-view opt-in', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ tagColumnsEnabled: true }))
    expect(loadChatConfig().tagColumnsEnabled).toBe(true)
  })

  it('respects stored confirmCloseSession=true', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ confirmCloseSession: true }))
    expect(loadChatConfig().confirmCloseSession).toBe(true)
  })

  it('shows turn stats by default', () => {
    expect(loadChatConfig().showTurnStats).toBe(true)
  })

  it('respects stored showTurnStats=false', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTurnStats: false }))
    expect(loadChatConfig().showTurnStats).toBe(false)
  })

  it('repairs a non-boolean showTurnStats value to the enabled default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTurnStats: 'no' }))
    expect(loadChatConfig().showTurnStats).toBe(true)
  })

  it('pins the latest prompt by default', () => {
    expect(loadChatConfig().pinLastPrompt).toBe(true)
  })

  it('adopts the new default for a stored config that predates the setting', () => {
    // Configs written before the sticky-banner setting existed carry no
    // pinLastPrompt key, so the DEFAULTS spread is what upgrades them.
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    const cfg = loadChatConfig()
    expect(cfg.pinLastPrompt).toBe(true)
    expect(cfg.showTimestamps).toBe(false)
  })

  it('keeps session cards detailed by default', () => {
    expect(loadChatConfig().compactSessionCards).toBe(false)
  })

  it('respects a stored compactSessionCards opt-in', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    expect(loadChatConfig().compactSessionCards).toBe(true)
  })

  it('repairs a non-boolean compactSessionCards value to the detailed default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: 'yes' }))
    expect(loadChatConfig().compactSessionCards).toBe(false)
  })

  it('respects stored pinLastPrompt=false', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ pinLastPrompt: false }))
    expect(loadChatConfig().pinLastPrompt).toBe(false)
  })

  it('repairs a non-boolean pinLastPrompt value to the enabled default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ pinLastPrompt: 'yes' }))
    expect(loadChatConfig().pinLastPrompt).toBe(true)
  })

  it('leaves an empty folder its body until the user opts in', () => {
    // OFF is the whole contract of this setting: it changes how every empty folder
    // in the sidebar reads and removes their only labelled create row, so a client
    // with no stored config must never inherit it.
    expect(loadChatConfig().hideEmptyFolderBody).toBe(false)
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    expect(loadChatConfig().hideEmptyFolderBody).toBe(false)
  })

  it('respects stored hideEmptyFolderBody=true', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ hideEmptyFolderBody: true }))
    expect(loadChatConfig().hideEmptyFolderBody).toBe(true)
  })

  it('repairs a non-boolean hideEmptyFolderBody value to the disabled default', () => {
    // A truthy string must not switch the feature on: the sidebar reads this flag
    // directly, so an unrepaired value would opt a user in by accident.
    localStorage.setItem('mc-chat-config', JSON.stringify({ hideEmptyFolderBody: 'yes' }))
    expect(loadChatConfig().hideEmptyFolderBody).toBe(false)
  })

  it('keeps empty folders shown unless the user opts in with a real boolean', () => {
    expect(loadChatConfig().hideEmptyFolders).toBe(false)
    localStorage.setItem('mc-chat-config', JSON.stringify({ hideEmptyFolders: 'yes' }))
    expect(loadChatConfig().hideEmptyFolders).toBe(false)
    localStorage.setItem('mc-chat-config', JSON.stringify({ hideEmptyFolders: true }))
    expect(loadChatConfig().hideEmptyFolders).toBe(true)
  })

  it('keeps collapsing long pastes until the user opts out', () => {
    // OFF is the contract: the chip is what keeps a very large paste from being
    // laid out in the composer and the sent bubble, so a client with no stored
    // config must never inherit the full-text shape.
    expect(loadChatConfig().showFullPastes).toBe(false)
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    expect(loadChatConfig().showFullPastes).toBe(false)
  })

  it('respects stored showFullPastes=true', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showFullPastes: true }))
    expect(loadChatConfig().showFullPastes).toBe(true)
  })

  it('repairs a non-boolean showFullPastes value to the collapsing default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showFullPastes: 'yes' }))
    expect(loadChatConfig().showFullPastes).toBe(false)
  })

  it('fencePastedCode defaults to true', () => {
    expect(loadChatConfig().fencePastedCode).toBe(true)
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    expect(loadChatConfig().fencePastedCode).toBe(true)
  })

  it('respects stored fencePastedCode=false', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ fencePastedCode: false }))
    expect(loadChatConfig().fencePastedCode).toBe(false)
  })

  it('repairs a non-boolean fencePastedCode value to true', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ fencePastedCode: 'no' }))
    expect(loadChatConfig().fencePastedCode).toBe(true)
  })

  it('keeps double-click-to-edit off until the user opts in', () => {
    // OFF is the contract: the gesture replaces native double-click word
    // selection on the bubble, so a client with no stored config (or one
    // stored before the key existed) must never inherit it.
    expect(loadChatConfig().doubleClickToEdit).toBe(false)
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    expect(loadChatConfig().doubleClickToEdit).toBe(false)
  })

  it('respects stored doubleClickToEdit=true', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ doubleClickToEdit: true }))
    expect(loadChatConfig().doubleClickToEdit).toBe(true)
  })

  it('repairs a non-boolean doubleClickToEdit value to the disabled default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ doubleClickToEdit: 'yes' }))
    expect(loadChatConfig().doubleClickToEdit).toBe(false)
  })

  it('keeps a sidebar click replacing the active tab until the user opts in', () => {
    // OFF is the contract: the replace is what keeps the tab strip hidden for
    // a user who never opened a second tab, so a client with no stored config
    // (or one stored before the key existed) must never inherit the opt-in.
    expect(loadChatConfig().sidebarClickOpensTab).toBe(false)
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    expect(loadChatConfig().sidebarClickOpensTab).toBe(false)
  })

  it('respects stored sidebarClickOpensTab=true', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ sidebarClickOpensTab: true }))
    expect(loadChatConfig().sidebarClickOpensTab).toBe(true)
  })

  it('repairs a non-boolean sidebarClickOpensTab value to the replace default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ sidebarClickOpensTab: 'yes' }))
    expect(loadChatConfig().sidebarClickOpensTab).toBe(false)
  })

  it('defaults messageFontSize to the pre-setting text-sm size', () => {
    expect(loadChatConfig().messageFontSize).toBe(DEFAULT_MESSAGE_FONT_SIZE)
  })

  it('respects a stored messageFontSize within bounds', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ messageFontSize: 18 }))
    expect(loadChatConfig().messageFontSize).toBe(18)
  })

  it('clamps a stored messageFontSize above the max', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ messageFontSize: MAX_MESSAGE_FONT_SIZE + 50 }))
    expect(loadChatConfig().messageFontSize).toBe(MAX_MESSAGE_FONT_SIZE)
  })

  it('clamps a stored messageFontSize below the min', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ messageFontSize: MIN_MESSAGE_FONT_SIZE - 50 }))
    expect(loadChatConfig().messageFontSize).toBe(MIN_MESSAGE_FONT_SIZE)
  })

  it('rounds a fractional stored messageFontSize', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ messageFontSize: 15.6 }))
    expect(loadChatConfig().messageFontSize).toBe(16)
  })

  it('repairs a non-number messageFontSize to the default', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ messageFontSize: 'huge' }))
    expect(loadChatConfig().messageFontSize).toBe(DEFAULT_MESSAGE_FONT_SIZE)
  })

  it('adopts the default messageFontSize for a stored config that predates the setting', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showTimestamps: false }))
    const cfg = loadChatConfig()
    expect(cfg.messageFontSize).toBe(DEFAULT_MESSAGE_FONT_SIZE)
    expect(cfg.showTimestamps).toBe(false)
  })
})
