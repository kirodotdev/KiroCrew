import { expect, it, onTestFinished, vi } from 'vitest'

it('restores channel and DM drafts from this tab and mirrors them for a relayed pane', async () => {
  const key = 'mc-bot-messaging-drafts'
  onTestFinished(() => { sessionStorage.removeItem(key) })
  const { setBotMessagingDraft } = await import('./useBotMessaging')
  setBotMessagingDraft('team', 'Channel draft')
  setBotMessagingDraft('dm', 'Direct reply')

  // As on a tab reload, initialize the store again with only sessionStorage left.
  vi.resetModules()
  const restored = await import('./useBotMessaging')
  const { isDraftKey } = await import('../../../lib/paneDraftMirror')
  expect(isDraftKey('session', key)).toBe(true)
  expect(restored.getBotMessagingDraft('team')).toBe('Channel draft')
  expect(restored.getBotMessagingDraft('dm')).toBe('Direct reply')
  restored.setBotMessagingDraft('team', '')
  expect(JSON.parse(sessionStorage.getItem(key) ?? '{}')).toEqual({ dm: 'Direct reply' })
})

it('does not count a draft left in a home channel, which has no message box', async () => {
  onTestFinished(() => { sessionStorage.removeItem('mc-bot-messaging-drafts') })
  vi.resetModules()
  const m = await import('./useBotMessaging')
  const { renderHookWithProviders } = await import('../../../test/helpers')
  m.setBotMessagingDraft('home-momo', 'left behind')
  const { result } = renderHookWithProviders(() => m.useBotMessagingDraftHeld())
  expect(result.current).toBe(false)
  const { act } = await import('@testing-library/react')
  act(() => { m.setBotMessagingDraft('team', 'still editable') })
  expect(result.current).toBe(true)
})
