/**
 * `loadEnglishRest` / `withEnglishRest`: the English keys a build leaves out of
 * the first load are registered once, next to the first-load keys, and a failed
 * load neither rejects nor sticks.
 *
 * Each test serves the rest under its own key: the i18next store outlives
 * `vi.resetModules()`, so a shared key would pass on an earlier test's load.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'

let loads = 0
let run = 0
/** The key this test's rest catalog holds. */
let restKey = ''

/** The rest chunk for the next import: this test's catalog, or a failed fetch. */
function serveRest(outcome: 'ok' | 'fail') {
  const leaf = restKey.split('.').pop() as string
  vi.doMock('virtual:kirocrew-en-rest', () => {
    loads += 1
    if (outcome === 'fail') throw new Error('chunk failed')
    return { default: { pages: { restOnly: { [leaf]: 'Loaded later' } } } }
  })
}

beforeEach(() => {
  vi.resetModules()
  loads = 0
  run += 1
  restKey = `pages.restOnly.title_${run}`
  serveRest('ok')
})

afterEach(() => {
  // Here rather than in the test, so a test that times out still hands the next one real timers.
  vi.useRealTimers()
  vi.doUnmock('virtual:kirocrew-en-rest')
  vi.restoreAllMocks()
})

/**
 * A listener for the late-strings event (and, to prove it stays quiet, for a
 * language change) on the shared i18next, detached when the test finishes
 * however it ends.
 */
function watchRepaints(
  i18next: { on: (e: string, f: () => void) => void; off: (e: string, f: () => void) => void },
  event: string,
) {
  const repaint = vi.fn()
  const languageChanged = vi.fn()
  i18next.on(event, repaint)
  i18next.on('languageChanged', languageChanged)
  onTestFinished(() => {
    i18next.off(event, repaint)
    i18next.off('languageChanged', languageChanged)
  })
  return { repaint, languageChanged }
}

async function freshModules() {
  const i18n = await import('./index')
  i18n.initI18n('en')
  const rest = await import('./enRest')
  return { ...i18n, ...rest }
}

describe('withEnglishRest', () => {
  it('settles with the lazy module only once the rest keys translate', async () => {
    const { withEnglishRest, i18next } = await freshModules()
    expect(i18next.t(restKey)).toBe(restKey)
    const mod = await withEnglishRest(Promise.resolve({ default: 'page' }))
    expect(mod).toEqual({ default: 'page' })
    expect(i18next.t(restKey)).toBe('Loaded later')
  })

  it('passes the lazy module rejection through unchanged', async () => {
    const { withEnglishRest } = await freshModules()
    const err = new Error('page chunk 404')
    await expect(withEnglishRest(Promise.reject(err))).rejects.toBe(err)
  })

  it('wraps a factory so each call settles after the rest, with its arguments passed on', async () => {
    const { withEnglishRestFactory, i18next } = await freshModules()
    const load = withEnglishRestFactory(async (name: string) => ({ default: name }))
    expect(await load('page')).toEqual({ default: 'page' })
    expect(i18next.t(restKey)).toBe('Loaded later')
  })
})

describe('loadEnglishRest', () => {
  it('registers the rest keys beside the first-load keys', async () => {
    const { loadEnglishRest, i18next } = await freshModules()
    expect(i18next.t(restKey)).toBe(restKey)
    await loadEnglishRest()
    expect(i18next.t(restKey)).toBe('Loaded later')
    expect(i18next.t('app.close')).toBe('Close')
  })

  it('loads once for concurrent and later calls', async () => {
    const { loadEnglishRest } = await freshModules()
    await Promise.all([loadEnglishRest(), loadEnglishRest()])
    await loadEnglishRest()
    expect(loads).toBe(1)
  })

  it('releases waiters on a stall, and repaints once the late rest lands', async () => {
    let land: () => void = () => {}
    const landed = new Promise<void>((resolve) => { land = resolve })
    const leaf = restKey.split('.').pop() as string
    vi.doMock('virtual:kirocrew-en-rest', async () => {
      await landed
      return { default: { pages: { restOnly: { [leaf]: 'Loaded later' } } } }
    })
    const { loadEnglishRest, i18next, CATALOG_LOAD_TIMEOUT_MS, STRINGS_ADDED_EVENT } = await freshModules()
    const { repaint, languageChanged } = watchRepaints(i18next, STRINGS_ADDED_EVENT)
    vi.useFakeTimers()
    const waiting = loadEnglishRest()
    await vi.advanceTimersByTimeAsync(CATALOG_LOAD_TIMEOUT_MS)
    await expect(waiting).resolves.toBeUndefined()
    expect(i18next.t(restKey)).toBe(restKey)
    expect(repaint).not.toHaveBeenCalled()

    land()
    await vi.waitFor(() => expect(i18next.t(restKey)).toBe('Loaded later'))
    expect(repaint).toHaveBeenCalledTimes(1)
    // The language did not change, so nothing claims it did.
    expect(languageChanged).not.toHaveBeenCalled()
  })

  it('repaints nothing when the rest lands before the stall', async () => {
    const { loadEnglishRest, i18next, STRINGS_ADDED_EVENT } = await freshModules()
    const { repaint } = watchRepaints(i18next, STRINGS_ADDED_EVENT)
    await loadEnglishRest()
    expect(repaint).not.toHaveBeenCalled()
  })

  it('resolves on a failed load, reports it, and the retry that succeeds repaints once', async () => {
    serveRest('fail')
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { loadEnglishRest, i18next, STRINGS_ADDED_EVENT } = await freshModules()
    const { repaint } = watchRepaints(i18next, STRINGS_ADDED_EVENT)
    await expect(loadEnglishRest()).resolves.toBeUndefined()
    expect(error).toHaveBeenCalledWith('i18n: loading the rest of the English catalog failed', expect.any(Error))
    expect(i18next.t(restKey)).toBe(restKey)

    // What rendered after the failure shows bare keys, so the retry that lands repaints it.
    serveRest('ok')
    await loadEnglishRest()
    expect(i18next.t(restKey)).toBe('Loaded later')
    expect(repaint).toHaveBeenCalledTimes(1)
  })
})
