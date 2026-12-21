import { describe, it, expect, vi } from 'vitest'
import { offlineMenuRow, offlineProps } from '../utils/offline'
import en from '../i18n/locales/en.manual.json'

describe('offlineProps', () => {
  it('returns only aria-disabled:false when online, leaving caller title/label intact', () => {
    expect(offlineProps(true, 'send', 'Send')).toEqual({ 'aria-disabled': false })
  })

  it('returns the offline tooltip + aria-disabled when offline (no label)', () => {
    expect(offlineProps(false, 'switch sessions')).toEqual({
      'aria-disabled': true,
      'data-offline': '',
      title: 'Gateway offline — reconnect to switch sessions',
    })
  })

  it('adds a disabled aria-label when a label is supplied and offline', () => {
    expect(offlineProps(false, 'send', 'Send')).toEqual({
      'aria-disabled': true,
      'data-offline': '',
      title: 'Gateway offline — reconnect to send',
      'aria-label': 'Send disabled — gateway offline',
    })
  })

  it('omits aria-label when no label is supplied', () => {
    expect(offlineProps(false, 'optimize')['aria-label']).toBeUndefined()
  })

  it('interpolates the verb into the tooltip', () => {
    expect(offlineProps(false, 'resume sessions').title).toBe(
      'Gateway offline — reconnect to resume sessions',
    )
  })
})

/** #52479: the page's first socket still opening is not an outage, so these say
 *  what the top bar says, and the control keeps its own name. */
describe('offlineProps / offlineMenuRow while the first socket opens', () => {
  const connecting = en.app.gateway_connecting

  it('describes the control with the connecting sentence and keeps its name', () => {
    expect(offlineProps(false, 'send', 'Send', true)).toEqual({ 'aria-disabled': true, title: connecting, 'aria-label': 'Send' })
  })

  it('sets no name when the caller gave none', () => {
    expect(offlineProps(false, 'switch sessions', undefined, true)).toEqual({ 'aria-disabled': true, title: connecting })
  })

  it('online wins over a stale connecting flag', () => {
    expect(offlineProps(true, 'send', 'Send', true)).toEqual({ 'aria-disabled': false })
  })

  it('a menu row still dims and refuses, in the connecting words', () => {
    const run = vi.fn()
    const row = offlineMenuRow(false, 'create sessions', 'New chat', run, true)
    expect(row).toMatchObject({ offline: true, 'aria-disabled': true, title: connecting, 'aria-label': 'New chat' })
    const e = { preventDefault: vi.fn() } as unknown as Event
    row.onSelect(e)
    expect(e.preventDefault).toHaveBeenCalled()
    expect(run).not.toHaveBeenCalled()
  })

  it('a menu row without the flag reads exactly as before', () => {
    expect(offlineMenuRow(false, 'create sessions', 'New chat', () => {})).toMatchObject({
      title: 'Gateway offline — reconnect to create sessions', 'aria-label': 'New chat disabled — gateway offline',
    })
  })
})
