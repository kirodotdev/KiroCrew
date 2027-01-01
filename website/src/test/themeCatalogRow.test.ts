import { describe, it, expect } from 'vitest'
import { themeEntryFromRow } from '../hooks/themeCatalogRow'

describe('themeEntryFromRow', () => {
  it('maps an editor-created theme without any source fields', () => {
    expect(themeEntryFromRow({ slug: 'sunset', name: 'Sunset', emoji: '🌇' })).toEqual({
      value: 'custom-sunset',
      label: '🌇 Sunset',
      custom: true,
      installed: false,
    })
  })

  it('carries a GitHub source as refreshable with its URL as the label', () => {
    expect(
      themeEntryFromRow({
        slug: 'lcars',
        name: 'LCARS',
        emoji: '🖖',
        source: 'installed',
        refreshable: true,
        install_source: { type: 'github', url: 'https://github.com/o/lcars' },
      }),
    ).toEqual({
      value: 'custom-lcars',
      label: '🖖 LCARS',
      custom: true,
      installed: true,
      refreshable: true,
      sourceRecorded: true,
      sourceLabel: 'https://github.com/o/lcars',
    })
  })

  it('labels a folder source with its path', () => {
    const entry = themeEntryFromRow({
      slug: 'lcars', name: 'LCARS', emoji: '🖖', source: 'installed',
      refreshable: true, install_source: { type: 'local', path: '/srv/lcars' },
    })
    expect(entry.sourceLabel).toBe('/srv/lcars')
  })

  it('marks a zip upload as recorded but not refreshable', () => {
    const entry = themeEntryFromRow({
      slug: 'z', name: 'Z', emoji: '🎨', source: 'installed',
      refreshable: false, install_source: { type: 'zip' },
    })
    expect(entry).toMatchObject({ refreshable: false, sourceRecorded: true })
    expect(entry.sourceLabel).toBeUndefined()
  })

  it('keeps a refreshable row without a label when the list leaves the locator out', () => {
    // A dashboard session that is neither the owner nor a teammate gets the type alone.
    const entry = themeEntryFromRow({
      slug: 'lcars', name: 'LCARS', emoji: '🖖', source: 'installed',
      refreshable: true, install_source: { type: 'github' },
    })
    expect(entry).toMatchObject({ refreshable: true, sourceRecorded: true })
    expect(entry.sourceLabel).toBeUndefined()
  })

  it('carries the official flag of a pack that ships with Kiro Crew', () => {
    // DisplayPanel leaves `official` entries out of the list with Edit and Delete.
    const entry = themeEntryFromRow({
      slug: 'kiro-christmas', name: 'Kiro Christmas', emoji: '🎄', source: 'installed',
      official: true, refreshable: false, install_source: null,
    })
    expect(entry).toMatchObject({ installed: true, official: true, refreshable: false })
  })

  it('marks a pack installed before sources were recorded', () => {
    const entry = themeEntryFromRow({
      slug: 'old', name: 'Old', emoji: '🎨', source: 'installed', refreshable: false, install_source: null,
    })
    expect(entry).toMatchObject({ refreshable: false, sourceRecorded: false })
  })

  it('treats a row with no source fields at all as not refreshable', () => {
    const entry = themeEntryFromRow({ slug: 'old', name: 'Old', emoji: '🎨', source: 'installed' })
    expect(entry).toMatchObject({ installed: true, refreshable: false, sourceRecorded: false })
  })
})
