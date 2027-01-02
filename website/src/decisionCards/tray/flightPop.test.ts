import { afterEach, describe, expect, it, vi } from 'vitest'

// framer-motion's animate, held: each call writes its first frame on the element and
// settles only when the test says so, so two pops can overlap on one count.
const runs: { el: HTMLElement; settle: () => void; stopped: boolean }[] = []
vi.mock('framer-motion', async (importOriginal) => ({
  ...(await importOriginal<typeof import('framer-motion')>()),
  animate: (el: HTMLElement) => {
    let settle = () => {}
    const p = new Promise<void>(r => { settle = r }) as Promise<void> & { stop: () => void }
    const run = { el, settle, stopped: false }
    p.stop = () => { run.stopped = true; settle() }
    el.style.transform = 'scale(1.5533)'
    el.style.color = 'rgb(240, 80, 80)'
    runs.push(run)
    return p
  },
}))

const { popCount } = await import('./flightLayer')

describe('the count\'s pop at a landing', () => {
  afterEach(() => { runs.length = 0 })

  it('puts back the styles the count had, also when a second landing pops it mid-pop', async () => {
    const el = document.createElement('span')
    el.style.color = 'var(--text)'
    popCount(el, 'rgb(240, 80, 80)')
    // The second landing comes while the first pop shows its enlarged, lit frame.
    popCount(el, 'rgb(240, 80, 80)')
    expect(runs[0].stopped).toBe(true)
    runs[1].settle()
    await Promise.resolve(); await Promise.resolve()
    expect(el.style.transform).toBe('')
    expect(el.style.color).toBe('var(--text)')
  })

  it('two landings inside one pop: the count ends with its own styles, and no stopped pop writes after', async () => {
    const el = document.createElement('span')
    el.style.color = 'var(--text)'
    popCount(el, 'rgb(240, 80, 80)')
    popCount(el, 'rgb(240, 80, 80)')
    popCount(el, 'rgb(240, 80, 80)')
    expect(runs[0].stopped && runs[1].stopped).toBe(true)
    // The stopped pops settle while the last one still runs: they leave it alone.
    await Promise.resolve(); await Promise.resolve()
    expect(el.style.transform).toBe('scale(1.5533)')
    runs[2].settle()
    await Promise.resolve(); await Promise.resolve()
    expect(el.style.transform).toBe('')
    expect(el.style.color).toBe('var(--text)')
  })

  it('ending a pop early puts the count back, and leaves a newer pop alone', () => {
    const el = document.createElement('span')
    const first = popCount(el, 'rgb(240, 80, 80)')
    const second = popCount(el, 'rgb(240, 80, 80)')
    first()
    expect(runs[1].stopped).toBe(false)
    second()
    expect(runs[1].stopped).toBe(true)
    expect(el.style.transform).toBe('')
  })

  it('a first pop that settles after a second one began does not undo the second', async () => {
    const el = document.createElement('span')
    popCount(el, 'rgb(240, 80, 80)')
    popCount(el, 'rgb(240, 80, 80)')
    runs[0].settle()
    await Promise.resolve(); await Promise.resolve()
    // Still the second pop's frame: only its own end restores the count.
    expect(el.style.transform).toBe('scale(1.5533)')
    runs[1].settle()
    await Promise.resolve(); await Promise.resolve()
    expect(el.style.transform).toBe('')
  })
})
