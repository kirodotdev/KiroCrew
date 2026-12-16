import { describe, it, expect, afterEach, vi } from 'vitest'
import { formatRelativeDate, itemTags, sourceLocation, tagsFromField, tagsToField } from './helpers'

// formatRelativeDate renders the "last synced" label on a knowledge source row
// (SourcesList.tsx -> StalenessIndicator). "today" and "yesterday" are
// calendar-day words to a user, so the buckets must count local calendar days,
// not elapsed 24-hour periods. Every date is built with the local Date
// constructor, so these hold in any host timezone.
describe('formatRelativeDate', () => {
  afterEach(() => { vi.useRealTimers() })

  const viewAt = (now: Date) => {
    vi.useFakeTimers()
    vi.setSystemTime(now)
  }

  it('labels a sync from yesterday evening as "yesterday" when viewed after midnight', () => {
    // 90 minutes elapsed, but a different calendar day.
    viewAt(new Date(2026, 9, 26, 0, 30, 0))
    expect(formatRelativeDate(new Date(2026, 9, 25, 23, 0, 0).toISOString())).toBe('yesterday')
  })

  it('labels a sync from two evenings ago as 2 days ago, not "yesterday", when viewed in the morning', () => {
    // 34 hours elapsed, but two calendar days back.
    viewAt(new Date(2026, 9, 26, 9, 0, 0))
    expect(formatRelativeDate(new Date(2026, 9, 24, 23, 0, 0).toISOString())).toBe('2d ago')
  })

  it('labels a sync from earlier the same day as "today"', () => {
    viewAt(new Date(2026, 9, 26, 23, 30, 0))
    expect(formatRelativeDate(new Date(2026, 9, 26, 0, 15, 0).toISOString())).toBe('today')
  })

  it('labels a future timestamp (clock skew) as "today"', () => {
    viewAt(new Date(2026, 9, 26, 12, 0, 0))
    expect(formatRelativeDate(new Date(2026, 9, 27, 1, 0, 0).toISOString())).toBe('today')
  })
})

// The store writes tags as a JSON array string, so an item with no tags
// arrives as "[]" and must read as none, not as the tag "[]".
describe('itemTags', () => {
  it('reads "[]", an empty string and no value as no tags', () => {
    expect(itemTags('[]')).toEqual([])
    expect(itemTags(' [ ] ')).toEqual([])
    expect(itemTags('')).toEqual([])
    expect(itemTags(undefined)).toEqual([])
  })

  it('reads a JSON array string as its tags', () => {
    expect(itemTags('["design", " review ", ""]')).toEqual(['design', 'review'])
  })

  it('reads a comma-separated string, as a tag edit sends it', () => {
    expect(itemTags('design, review,')).toEqual(['design', 'review'])
  })

  it('reads an array as its tags', () => {
    expect(itemTags(['design', ' ', 'review'])).toEqual(['design', 'review'])
  })

  it('keeps a bracketed text that is not JSON as a comma list', () => {
    expect(itemTags('[draft')).toEqual(['[draft'])
  })
})

describe('tagsToField / tagsFromField', () => {
  it('round-trips tags holding a comma, a quote, or neither', () => {
    for (const tags of [[], ['a'], ['a,b', 'c'], ['say "hi"', 'x'], ['"', ',', 'a, "b", c']]) {
      expect(tagsFromField(tagsToField(tags))).toEqual(tags)
    }
  })

  it('quotes only a tag that needs it', () => {
    expect(tagsToField(['ops', 'a,b', 'say "hi"'])).toBe('ops, "a,b", "say ""hi"""')
  })

  it('reads plain typing as a comma list and drops empty entries', () => {
    expect(tagsFromField(' ops ,, ledger, ')).toEqual(['ops', 'ledger'])
  })

  it('keeps a quote inside an unquoted tag as text', () => {
    expect(tagsFromField('it"s, b')).toEqual(['it"s', 'b'])
  })
})

describe('sourceLocation', () => {
  it('shows nothing for an internal handle', () => {
    for (const uri of ['artifact://', 'upload://notes.md', 'agent://x', 'code://repo', 'bedrock-kb://us-east-1/ABC']) {
      expect(sourceLocation(uri)).toBe('')
    }
  })

  it('keeps a folder path, a Windows path and a web or file address', () => {
    expect(sourceLocation('/home/u/notes')).toBe('/home/u/notes')
    expect(sourceLocation('C:\\notes')).toBe('C:\\notes')
    expect(sourceLocation('https://example.com/doc')).toBe('https://example.com/doc')
    expect(sourceLocation('file:///srv/doc.md')).toBe('file:///srv/doc.md')
    expect(sourceLocation(undefined)).toBe('')
  })
})
