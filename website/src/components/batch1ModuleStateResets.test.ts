/**
 * Module state in api/, app-sdk/, apps/, chat-core/ and components/ starts fresh in
 * every test (#45455).
 *
 * Each pair runs in order: the first test leaves state through the module's own API,
 * and the second reads it back and expects what the module holds when it loads. The
 * second passes only because the module registers its reset with
 * `registerModuleStateReset`, which integration/setup.ts runs before each test.
 */
import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

import { newQueryClient, recoverableQueryClients, registerRecoverableQueryClient } from '../api/queryClient'
import { noteSignInCommand, signInCommand } from '../api/signInCommand'
import { appQueryClient } from '../app-sdk/appQueryClient'
import { resolveAppQueryKey } from '../apps/appCacheRetention'
import { isDictated, markDictated } from '../chat-core/composer/dictationProvenance'
import { readMicOwner, setMicOwner } from '../chat-core/composer/useComposerVoice'
import { abortPendingSends, holdForStop } from '../chat-core/transport/sendTurn'
import { getTopBarWidgets, registerTopBarWidgets } from '../apps/topBarWidgets'
import { allowHoldsOf, setAllowHold } from './blockedLinkRecords'
import { canRenderMobileConnectKind, registerMobileConnectRenderer } from './mobileConnectRenderers'
import {
  openGlobalChatSearch,
  useGlobalChatSearchOpen,
} from './globalChatSearch/globalChatSearchStore'

const GATEWAY_COMMAND = 'docker exec crew kirocrew token'

describe('api/signInCommand', () => {
  it('a test hears a gateway sign-in command', () => {
    noteSignInCommand(GATEWAY_COMMAND)
    expect(signInCommand()).toBe(GATEWAY_COMMAND)
  })

  it('the next test names the catalog command again', () => {
    expect(signInCommand()).not.toBe(GATEWAY_COMMAND)
  })
})

describe('api/queryClient', () => {
  it('a test registers a recoverable client', () => {
    registerRecoverableQueryClient(newQueryClient())
    expect(recoverableQueryClients()).toHaveLength(2)
  })

  it('the next test sweeps only the dashboard client', () => {
    expect(recoverableQueryClients()).toHaveLength(1)
  })
})

describe('app-sdk/appQueryClient', () => {
  // The same body twice: each test starts from an empty cache and leaves data in it.
  const startsEmpty = () => {
    const client = appQueryClient('batch1-app', 'dashboard:ui')
    expect(client.getQueryData(['batch1-items'])).toBeUndefined()
    client.setQueryData(['batch1-items'], ['row'])
  }

  it('a test caches data on an app client', startsEmpty)

  it('the next test gets a new client with an empty cache', startsEmpty)
})

describe('apps/appCacheRetention', () => {
  it('a test sees the double-prefix warning', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    resolveAppQueryKey('batch1-app', ['batch1-app', 'items'])
    expect(warn).toHaveBeenCalledTimes(1)
    warn.mockRestore()
  })

  it('the next test sees it again', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    resolveAppQueryKey('batch1-app', ['batch1-app', 'items'])
    expect(warn).toHaveBeenCalledTimes(1)
    warn.mockRestore()
  })
})

describe('apps/topBarWidgets', () => {
  it('a test registers a widget', () => {
    registerTopBarWidgets([{ id: 'batch1-widget', component: () => null }])
    expect(getTopBarWidgets().some((w) => w.id === 'batch1-widget')).toBe(true)
  })

  it('the next test finds only the widgets registered at load', () => {
    expect(getTopBarWidgets().some((w) => w.id === 'batch1-widget')).toBe(false)
  })
})

describe('chat-core/composer/dictationProvenance', () => {
  it('a test marks a composer as dictated', () => {
    markDictated('batch1-session')
    expect(isDictated('batch1-session')).toBe(true)
  })

  it('the next test finds no mark', () => {
    expect(isDictated('batch1-session')).toBe(false)
  })
})

describe('chat-core/composer/useComposerVoice', () => {
  it('a test takes the microphone', () => {
    setMicOwner('batch1-composer', 'batch1-session')
    expect(readMicOwner()).toBe('batch1-composer')
  })

  it('the next test finds the microphone free', () => {
    expect(readMicOwner()).toBeNull()
  })
})

describe('chat-core/transport/sendTurn', () => {
  it('a test holds a send and stops it', () => {
    holdForStop('batch1-slot')
    expect(abortPendingSends('batch1-slot')).toBe(true)
  })

  it('the next test has no send held or cancelled', () => {
    expect(abortPendingSends('batch1-slot')).toBe(false)
  })
})

describe('components/blockedLinkRecords', () => {
  it('a test holds an allowed host', () => {
    setAllowHold('batch1-reply', 'example.com', {
      workspace: 'ws', records: [], outcome: 'allowed', cardId: 'rx-link-example.com', entry: 0,
    })
    expect(allowHoldsOf('batch1-reply')?.has('example.com')).toBe(true)
  })

  it('the next test finds no hold', () => {
    expect(allowHoldsOf('batch1-reply')).toBeUndefined()
  })
})

describe('components/mobileConnectRenderers', () => {
  it('a test registers a renderer', () => {
    registerMobileConnectRenderer({ kind: 'batch1_qr', component: () => null })
    expect(canRenderMobileConnectKind('batch1_qr')).toBe(true)
  })

  it('the next test finds only the renderers registered at load', () => {
    expect(canRenderMobileConnectKind('batch1_qr')).toBe(false)
  })
})

describe('components/globalChatSearch/globalChatSearchStore', () => {
  it('a test opens the dialog', () => {
    openGlobalChatSearch()
    const { result, unmount } = renderHook(() => useGlobalChatSearchOpen())
    expect(result.current).toBe(true)
    unmount()
  })

  it('the next test finds it closed', () => {
    const { result, unmount } = renderHook(() => useGlobalChatSearchOpen())
    expect(result.current).toBe(false)
    unmount()
  })
})
