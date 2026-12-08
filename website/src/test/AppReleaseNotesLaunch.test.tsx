/**
 * When the app release-notes dialog opens and what closing it records
 * (rfc-app-release-notes §7): one fetch after the hold first clears, a silent
 * baseline for each pending app, at most one opening per load, and seen on close.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Route, Routes, useLocation } from 'react-router-dom'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import AppReleaseNotesLaunch, { appReleaseNotesHeld, type LaunchDialogsState } from '../components/appReleaseNotes/AppReleaseNotesLaunch'
import type { AppReleaseNotesListing } from '../components/appReleaseNotes/appReleaseNotesData'

const part = (name: string, keys: string[], omittedKeys: string[] = []) => ({
  name, displayName: `${name} display`, glyph: '', hasPage: true, introduced: true,
  sections: keys.map(key => ({ key, title: key, body: `body ${key}` })), omittedKeys,
})

const LISTING: AppReleaseNotesListing = {
  apps: [part('alpha', ['a2', 'a1'], ['a0']), part('beta', ['b1'])],
  baselinePending: ['fresh'],
}

const dialog = () => screen.findByRole('dialog', { name: i18nT('components.appReleaseNotes.title') })

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>
}

function renderLaunch(held: boolean) {
  const ui = (h: boolean) => (
    <Routes>
      <Route path="*" element={<><AppReleaseNotesLaunch held={h} /><Where /></>} />
    </Routes>
  )
  const view = renderWithProviders(ui(held), { route: '/chat' })
  return { ...view, setHeld: (h: boolean) => view.rerender(ui(h)) }
}

let list: ReturnType<typeof vi.spyOn>
let seen: ReturnType<typeof vi.spyOn>
let mute: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
  list = vi.spyOn(api, 'releaseNotesApps').mockResolvedValue(structuredClone(LISTING))
  seen = vi.spyOn(api, 'markReleaseNotesSeen').mockResolvedValue({ baselined: true, introduced: true, muted: false })
  mute = vi.spyOn(api, 'muteReleaseNotes').mockResolvedValue({ baselined: true, introduced: true, muted: true })
})

const seenCalls = () => seen.mock.calls.map(c => [c[0], c[1]])

describe('AppReleaseNotesLaunch', () => {
  it('fetches nothing while held, then once after the hold clears', async () => {
    const view = renderLaunch(true)
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    expect(list).not.toHaveBeenCalled()
    view.setHeld(false)
    await dialog()
    view.setHeld(true)
    view.setHeld(false)
    expect(list).toHaveBeenCalledTimes(1)
  })

  it('never asks for another person’s tab', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    renderLaunch(false)
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    expect(list).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('baselines each pending app once after the fetch and never shows it', async () => {
    renderLaunch(false)
    await dialog()
    await waitFor(() => expect(seenCalls()).toEqual([['fresh', { baseline: true }]]))
    expect(screen.queryByTestId('app-release-notes-part-fresh')).toBeNull()
  })

  it('waits with the fetched state when the hold comes back before it opens', async () => {
    let resolve: (v: AppReleaseNotesListing) => void = () => {}
    list.mockImplementation(() => new Promise(r => { resolve = r }))
    const view = renderLaunch(false)
    await waitFor(() => expect(list).toHaveBeenCalled())
    view.setHeld(true)
    await act(async () => { resolve(structuredClone(LISTING)) })
    await waitFor(() => expect(seenCalls()).toEqual([['fresh', { baseline: true }]]))
    expect(screen.queryByRole('dialog')).toBeNull()
    view.setHeld(false)
    await dialog()
    expect(list).toHaveBeenCalledTimes(1)
  })

  it('on close, posts each shown app’s keys and omitted keys, and does not open again', async () => {
    const view = renderLaunch(false)
    fireEvent.click(within(await dialog()).getAllByRole('button', { name: i18nT('app.close') })[0])
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(seenCalls()).toEqual([
      ['fresh', { baseline: true }],
      ['alpha', { keys: ['a2', 'a1', 'a0'] }],
      ['beta', { keys: ['b1'] }],
    ])
    view.setHeld(true)
    view.setHeld(false)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(list).toHaveBeenCalledTimes(1)
  })

  it('closes on Escape like the Close button', async () => {
    renderLaunch(false)
    const open = await dialog()
    // The focus trap's key listener is installed in an effect; focus inside is its signal.
    await waitFor(() => expect(open.contains(document.activeElement)).toBe(true))
    fireEvent.keyDown(document.activeElement as Element, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(seenCalls().map(c => c[0])).toEqual(['fresh', 'alpha', 'beta'])
  })

  it('does not retry a seen post that failed', async () => {
    seen.mockRejectedValue(new Error('offline'))
    renderLaunch(false)
    fireEvent.click(within(await dialog()).getAllByRole('button', { name: i18nT('app.close') })[0])
    await waitFor(() => expect(seen).toHaveBeenCalledTimes(3))
    await act(async () => { await Promise.resolve() })
    expect(seen).toHaveBeenCalledTimes(3)
  })

  it('a failed seen post leaves the sections for the next load to show again', async () => {
    seen.mockRejectedValue(new Error('offline'))
    const first = renderLaunch(false)
    fireEvent.click(within(await dialog()).getAllByRole('button', { name: i18nT('app.close') })[0])
    await waitFor(() => expect(seen).toHaveBeenCalledTimes(3))
    first.unmount()
    // A new page load: the server still lists them, since nothing was recorded.
    renderLaunch(false)
    expect(within(await dialog()).getByTestId('app-release-notes-part-alpha')).toBeInTheDocument()
  })

  it('mute removes the part, posts the mute and marks its sections seen; the last mute closes', async () => {
    renderLaunch(false)
    const open = await dialog()
    fireEvent.click(within(within(open).getByTestId('app-release-notes-part-alpha')).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') }))
    expect(within(open).queryByTestId('app-release-notes-part-alpha')).toBeNull()
    await waitFor(() => expect(mute).toHaveBeenCalledWith('alpha', true))
    expect(seenCalls()).toContainEqual(['alpha', { keys: ['a2', 'a1', 'a0'] }])
    fireEvent.click(within(within(open).getByTestId('app-release-notes-part-beta')).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(mute.mock.calls).toEqual([['alpha', true], ['beta', true]])
    // Each app's keys were posted once, at its mute; the close that followed added none.
    expect(seenCalls().filter(c => c[0] !== 'fresh')).toEqual([['alpha', { keys: ['a2', 'a1', 'a0'] }], ['beta', { keys: ['b1'] }]])
  })

  it('says so when a mute did not save while other parts remain', async () => {
    mute.mockRejectedValue(new Error('nope'))
    renderLaunch(false)
    const open = await dialog()
    fireEvent.click(within(within(open).getByTestId('app-release-notes-part-alpha')).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') }))
    expect(await within(open).findByTestId('app-release-notes-mute-failed')).toBeInTheDocument()
  })

  it('keeps the dialog open to say so when the last part’s mute did not save', async () => {
    mute.mockRejectedValue(new Error('nope'))
    list.mockResolvedValue({ apps: [part('alpha', ['a1'])], baselinePending: [] })
    renderLaunch(false)
    const open = await dialog()
    fireEvent.click(within(open).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') }))
    expect(await within(open).findByTestId('app-release-notes-mute-failed')).toBeInTheDocument()
    expect(within(open).queryByTestId('app-release-notes-part-alpha')).toBeNull()
    fireEvent.click(within(open).getAllByRole('button', { name: i18nT('app.close') })[0])
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // Its keys went once, at the mute; the close added none.
    expect(seenCalls()).toEqual([['alpha', { keys: ['a1'] }]])
  })

  it('with two mutes in flight, closes only once both saved, and stays open when the earlier one failed', async () => {
    const settle: Record<string, { ok: () => void; fail: () => void }> = {}
    mute.mockImplementation((name: string) => new Promise((resolve, reject) => {
      settle[name] = { ok: () => resolve({ baselined: true, introduced: true, muted: true }), fail: () => reject(new Error('nope')) }
    }))
    renderLaunch(false)
    const open = await dialog()
    const muteButton = (name: string) => within(within(open).getByTestId(`app-release-notes-part-${name}`)).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') })
    fireEvent.click(muteButton('alpha'))
    fireEvent.click(muteButton('beta'))
    await act(async () => { settle.beta.ok() })
    // alpha's save is still out: the empty dialog waits for it.
    expect(screen.getByRole('dialog', { name: i18nT('components.appReleaseNotes.title') })).toBeInTheDocument()
    await act(async () => { settle.alpha.fail() })
    expect(await within(open).findByTestId('app-release-notes-mute-failed')).toBeInTheDocument()
  })

  it('with two mutes in flight that both save, closes once the later-settling one lands', async () => {
    const settle: Record<string, () => void> = {}
    mute.mockImplementation((name: string) => new Promise(resolve => { settle[name] = () => resolve({ baselined: true, introduced: true, muted: true }) }))
    renderLaunch(false)
    const open = await dialog()
    for (const name of ['alpha', 'beta']) {
      fireEvent.click(within(within(open).getByTestId(`app-release-notes-part-${name}`)).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') }))
    }
    await act(async () => { settle.beta() })
    expect(screen.getByRole('dialog', { name: i18nT('components.appReleaseNotes.title') })).toBeInTheDocument()
    await act(async () => { settle.alpha() })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('Open records what was shown and goes to the app’s page', async () => {
    renderLaunch(false)
    fireEvent.click(within(await dialog()).getByRole('button', { name: 'Open beta display' }))
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/apps/beta'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(seenCalls().map(c => c[0])).toEqual(['fresh', 'alpha', 'beta'])
  })

  it('opens nothing when no app has notes', async () => {
    list.mockResolvedValue({ apps: [], baselinePending: [] })
    renderLaunch(false)
    await waitFor(() => expect(list).toHaveBeenCalled())
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(seen).not.toHaveBeenCalled()
  })
})

describe('appReleaseNotesHeld', () => {
  const clear: LaunchDialogsState = {
    changelogSettled: true, showChangelog: false, updating: false, showUpdateModal: false,
    updateModalOpen: false, updateFoundOpen: false, shortcutsOpen: false, firstRunUnfinished: false, mobileConnectOpen: false,
  }

  it('is released only when every other launch dialog has settled', () => {
    expect(appReleaseNotesHeld(clear)).toBe(false)
  })

  it.each([
    ['the changelog has not decided', { changelogSettled: false }],
    ['What’s new is open', { showChangelog: true }],
    ['the update overlay is up', { updating: true }],
    ['the update overlay is asked for', { showUpdateModal: true }],
    ['UpdateModal is open', { updateModalOpen: true }],
    ['UpdateFoundModal is open', { updateFoundOpen: true }],
    ['the shortcuts dialog is open', { shortcutsOpen: true }],
    ['first run is unfinished', { firstRunUnfinished: true }],
    ['mobile connect is open', { mobileConnectOpen: true }],
  ])('holds while %s', (_label, over) => {
    expect(appReleaseNotesHeld({ ...clear, ...over })).toBe(true)
  })
})
