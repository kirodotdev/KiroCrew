/**
 * Every id-shaped value the windows show must have a label.
 *
 * The failure this guards is not a crash — it is a lowercase English id appearing
 * in a Bengali sentence: the same value shown translated in one place and raw in
 * another. The activity kinds are labelled only by the Mochi page, which ships
 * from the app's own repository with its check against the backend that writes
 * them; the vocabulary below is the windows'.
 */
import { describe, expect, it } from 'vitest'

import {
  MOOD_LABEL_KEY,
  WATCH_KIND_KEY,
  watchKindLabel,
} from '../i18nKeys'

describe('watch kinds', () => {
  it('covers the seed kinds and both time-triggered kinds', () => {
    expect(Object.keys(WATCH_KIND_KEY).sort()).toEqual([
      'custom',
      'meeting',
      'reminder',
      'url',
    ])
  })

  it('a category the user typed themselves passes through verbatim', () => {
    // The add form lets a user name their own category; that word is theirs.
    expect(watchKindLabel('flight-prices')).toBe('flight-prices')
  })
})

describe('no vocabulary is rendered raw', () => {
  it('the moods the dashboard charts all have labels', () => {
    // Both the Mood card and the Top-moods chips draw from this vocabulary; the
    // bug was one of them bypassing it.
    for (const mood of ['busy', 'curious', 'happy', 'scared', 'sleepy']) {
      expect(MOOD_LABEL_KEY).toHaveProperty(mood)
    }
  })
})
