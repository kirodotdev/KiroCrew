/**
 * A read a person waits on may use one place more than the background reads, and the
 * line it is in outlives an `await`.
 *
 * Four background reads that answer slowly fill every background place. The page of the
 * chat a person clicks still goes out at once, on the one place that is theirs.
 */
import { QueryClient } from '@tanstack/react-query'
import { beforeEach, describe, expect, it } from 'vitest'
import { FRONT_READ_GATE_WIDTH, READ_GATE_WIDTH, asFrontRead, frontUntilRead, gatedRead, keepReadLine } from './readGate'

let out: string[] = []
let answers = new Map<string, () => void>()

beforeEach(() => {
  out = []
  answers = new Map()
})

/** A read of the gateway that is out until `answer(name)`. */
function read(name: string): Promise<Response> {
  return gatedRead(`/api/${name}`, null, () => {
    out.push(name)
    return new Promise<Response>(resolve => answers.set(name, () => resolve(new Response(null, { status: 200 }))))
  })
}
const readFront = (name: string) => asFrontRead(() => read(name))

/** *name* is answered, and whatever that lets out is out. */
async function answer(name: string, reading: Promise<Response>): Promise<void> {
  answers.get(name)?.()
  await reading
  await new Promise(resolve => setTimeout(resolve, 0))
}

describe('the place kept for a read a person waits on', () => {
  it('goes out past four background reads, and leaves the browser a connection for a send', () => {
    for (let i = 0; i < READ_GATE_WIDTH; i++) void read(`list-${i}`)
    void read('one more list')
    expect(out).toHaveLength(READ_GATE_WIDTH)

    void readFront('clicked chat')
    expect(out.at(-1)).toBe('clicked chat')

    // One such place, so the browser's sixth connection is never used by a read.
    void readFront('another click')
    expect(out).toHaveLength(FRONT_READ_GATE_WIDTH)
    expect(FRONT_READ_GATE_WIDTH).toBeLessThan(6)
  })

  it('goes to the next front read, and never to a background one', async () => {
    const lists = Array.from({ length: READ_GATE_WIDTH }, (_, i) => read(`list-${i}`))
    void read('waiting list')
    const clicked = readFront('clicked chat')
    void readFront('second click')

    await answer('clicked chat', clicked)
    expect(out.at(-1)).toBe('second click')

    // Five are out again. The first one done leaves four, which is all a background read may see.
    await answer('list-0', lists[0])
    expect(out).not.toContain('waiting list')
    await answer('list-1', lists[1])
    expect(out.at(-1)).toBe('waiting list')
  })
})

describe('a read that is asked for again later', () => {
  it('stays in the line the first ask was in', async () => {
    const again = asFrontRead(() => keepReadLine(() => read('clicked chat again')))
    const backgroundAgain = keepReadLine(() => read('list again'))
    for (let i = 0; i < READ_GATE_WIDTH; i++) void read(`list-${i}`)
    await Promise.resolve()

    void backgroundAgain()
    expect(out).not.toContain('list again')
    void again()
    expect(out.at(-1)).toBe('clicked chat again')
  })
})

describe('the list a page is empty without', () => {
  it('is read in front until it has data, and in the ordinary line from then on', () => {
    const client = new QueryClient()
    const page = { client, queryKey: ['artifacts'] }
    for (let i = 0; i < READ_GATE_WIDTH; i++) void read(`list-${i}`)

    void frontUntilRead(page, () => read('the page'))
    expect(out.at(-1)).toBe('the page')

    client.setQueryData(['artifacts'], [])
    void frontUntilRead(page, () => read('a refresh under it'))
    expect(out).not.toContain('a refresh under it')
  })
})
