/**
 * "What's new in your apps" (rfc-app-release-notes §4.2, §6): the host draws
 * every region but each app's notes, and re-enforces the caps on the client.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import AppReleaseNotesDialog from '../components/appReleaseNotes/AppReleaseNotesDialog'
import {
  MAX_BODY_UNITS,
  capDisplayName,
  normalizeListing,
  seenKeysFor,
  type AppReleaseNotesPart,
} from '../components/appReleaseNotes/appReleaseNotesData'

const part = (name: string, over: Partial<AppReleaseNotesPart> = {}): AppReleaseNotesPart => ({
  name,
  displayName: `${name} display`,
  glyph: '',
  hasPage: true,
  introduced: true,
  sections: [{ key: `${name}-1.0`, title: `${name} 1.0`, body: `Notes of ${name}.` }],
  omittedKeys: [],
  ...over,
})

function renderDialog(parts: AppReleaseNotesPart[], muteFailed = '') {
  const handlers = { onClose: vi.fn(), onOpen: vi.fn(), onMute: vi.fn() }
  renderWithProviders(<AppReleaseNotesDialog parts={parts} muteFailed={muteFailed} {...handlers} />)
  return handlers
}

describe('AppReleaseNotesDialog', () => {
  it('draws one part per app, each with its own header, provenance line and mute', () => {
    const handlers = renderDialog([part('alpha'), part('beta'), part('gamma')])
    const dialog = screen.getByRole('dialog', { name: i18nT('components.appReleaseNotes.title') })
    expect(within(dialog).queryByText(/Update when I restart|View full changelog/)).toBeNull()
    for (const name of ['alpha', 'beta', 'gamma']) {
      const section = screen.getByTestId(`app-release-notes-part-${name}`)
      expect(within(section).getByRole('heading', { level: 3 }).textContent).toBe(`${name} display`)
      const provenance = within(section).getByTestId('app-release-notes-provenance')
      expect(within(provenance).getByText(name).tagName).toBe('CODE')
      expect(provenance.textContent).toContain('Kiro Crew did not write them')
      expect(within(section).getByText(`Notes of ${name}.`)).toBeInTheDocument()
      within(section).getByRole('button', { name: i18nT('components.appReleaseNotes.mute') }).click()
    }
    expect(handlers.onMute.mock.calls.map(c => c[0])).toEqual(['alpha', 'beta', 'gamma'])
  })

  it('shows the first-time line only while the app is not introduced', () => {
    renderDialog([part('fresh', { introduced: false }), part('known')])
    expect(within(screen.getByTestId('app-release-notes-part-fresh')).getByTestId('app-release-notes-first-time').textContent)
      .toBe(i18nT('components.appReleaseNotes.first_time', { name: 'fresh display' }))
    expect(within(screen.getByTestId('app-release-notes-part-known')).queryByTestId('app-release-notes-first-time')).toBeNull()
  })

  it('offers Open only for an app with a page', () => {
    const handlers = renderDialog([part('paged'), part('pageless', { hasPage: false })])
    within(screen.getByTestId('app-release-notes-part-paged')).getByRole('button', { name: 'Open paged display' }).click()
    expect(handlers.onOpen).toHaveBeenCalledWith('paged')
    expect(within(screen.getByTestId('app-release-notes-part-pageless')).queryByRole('button', { name: /^Open/ })).toBeNull()
  })

  it('says how many earlier updates are not shown, and when a body was shortened', () => {
    renderDialog([
      part('many', { omittedKeys: ['a', 'b', 'c'], sections: [{ key: 'k', title: 't', body: 'b', truncated: true }] }),
      part('one', { omittedKeys: ['a'], hasPage: false, sections: [{ key: 'k', title: 't', body: 'b', truncated: true }] }),
      part('none'),
    ])
    const many = screen.getByTestId('app-release-notes-part-many')
    expect(within(many).getByTestId('app-release-notes-omitted').textContent).toBe('3 earlier updates are not shown.')
    expect(within(many).getByTestId('app-release-notes-shortened').textContent).toBe('Shortened. Open many display for the full notes.')
    const one = screen.getByTestId('app-release-notes-part-one')
    expect(within(one).getByTestId('app-release-notes-omitted').textContent).toBe('1 earlier update is not shown.')
    expect(within(one).getByTestId('app-release-notes-shortened').textContent).toBe('Shortened.')
    const none = screen.getByTestId('app-release-notes-part-none')
    expect(within(none).queryByTestId('app-release-notes-omitted')).toBeNull()
    expect(within(none).queryByTestId('app-release-notes-shortened')).toBeNull()
  })

  it('uses a host glyph only from the app set, never Package', () => {
    renderDialog([part('pkg', { glyph: 'Package' }), part('bug', { glyph: 'Bug' }), part('odd', { glyph: 'toString' })])
    const glyphOf = (name: string) => screen.getByTestId(`app-release-notes-part-${name}`).querySelector('h3 svg')?.getAttribute('class') ?? ''
    expect(glyphOf('pkg')).toContain('lucide-app-window')
    expect(glyphOf('bug')).toContain('lucide-bug')
    expect(glyphOf('odd')).toContain('lucide-app-window')
    expect(screen.getByRole('dialog').querySelector('.lucide-package')).toBeNull()
  })

  it('closes from Close and from the X', () => {
    const handlers = renderDialog([part('alpha')])
    screen.getAllByRole('button', { name: i18nT('app.close') }).forEach(b => b.click())
    expect(handlers.onClose).toHaveBeenCalledTimes(2)
  })

  it('says when a mute did not save', () => {
    renderDialog([part('alpha')], 'beta display')
    expect(screen.getByTestId('app-release-notes-mute-failed').textContent)
      .toContain(i18nT('components.appReleaseNotes.mute_failed', { name: 'beta display' }))
  })
})

describe('the client caps', () => {
  const rawPart = (name: string, sections: number, extra: Record<string, unknown> = {}) => ({
    name, displayName: name, glyph: '', hasPage: true, introduced: true,
    sections: Array.from({ length: sections }, (_, i) => ({ key: `${name}-${i}`, title: `t${i}`, body: 'b' })),
    omittedKeys: [],
    ...extra,
  })

  it('keeps three apps in install-name order; a fourth waits', () => {
    const listing = normalizeListing({ apps: [rawPart('d', 1), rawPart('b', 1), rawPart('a', 1), rawPart('c', 1)], baselinePending: [] })
    expect(listing.apps.map(p => p.name)).toEqual(['a', 'b', 'c'])
  })

  it('shows ten sections and acknowledges the rest with the omitted keys', () => {
    const [p] = normalizeListing({ apps: [rawPart('a', 12, { omittedKeys: ['a-old'] })], baselinePending: [] }).apps
    expect(p.sections).toHaveLength(10)
    expect(p.omittedKeys).toEqual(['a-10', 'a-11', 'a-old'])
    expect(seenKeysFor(p)).toEqual([...p.sections.map(s => s.key), 'a-10', 'a-11', 'a-old'])
  })

  it('cuts a display name at 40 units with an ellipsis, a title at 200, a body at a line', () => {
    expect(capDisplayName('x'.repeat(40))).toBe('x'.repeat(40))
    expect(capDisplayName('x'.repeat(41))).toBe('x'.repeat(39) + '…')
    const body = ('line\n'.repeat(Math.ceil(MAX_BODY_UNITS / 5) + 10))
    const [p] = normalizeListing({ apps: [{ ...rawPart('a', 0), sections: [{ key: 'k', title: 'T'.repeat(250), body }] }] }).apps
    expect(p.sections[0].title).toHaveLength(200)
    expect(p.sections[0].body.length).toBeLessThanOrEqual(MAX_BODY_UNITS)
    expect(p.sections[0].body.endsWith('line')).toBe(true)
    expect(p.sections[0].truncated).toBe(true)
  })

  it('drops malformed rows and an app with nothing to show', () => {
    const listing = normalizeListing({ apps: [null, 'x', { name: '' }, rawPart('empty', 0), { ...rawPart('a', 1), sections: [{ key: '' }, { key: 'ok', title: 1, body: null }] }], baselinePending: ['p', 3, 'p'] })
    expect(listing.apps.map(p => [p.name, p.sections.map(s => [s.key, s.title, s.body])])).toEqual([['a', [['ok', '', '']]]])
    expect(listing.baselinePending).toEqual(['p'])
  })
})
