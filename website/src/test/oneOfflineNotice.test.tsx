/**
 * While the gateway is away the ConnectionBanner is the one notice: a read that
 * failed only because of that draws nothing. A pressed action, a save, an unsent
 * message, a failure from before the outage and one from after it always show.
 *
 * Requests go through the real transport (`apiTransport`) over a faked `fetch`,
 * and reads through the dashboard's own query client, so each case starts from
 * what the wire says and not from a hand-made message.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useState, type ReactNode } from 'react'
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { QueryClientProvider, useMutation, useQuery, type QueryClient } from '@tanstack/react-query'
import '../api/client'
import { apiTransport } from '../api/apiTransport'
import { newQueryClient, registerRecoverableQueryClient } from '../api/queryClient'
import { getTransportOutage, noteTransportResponse, OUTAGE_SETTLE_MS, transportFailureCause } from '../api/transportHealth'
import ConnectionBanner from '../components/ConnectionBanner'
import ErrorNotice, { HiddenWhileWaiting } from '../components/ErrorNotice'
import { lazyRetry } from '../components/lazyRetry'
import { i18nT } from '../i18n/t'
import { useTranscriptAway } from '../pages/chat/page/welcomeState'
import { setGatewayConnected } from '../utils/errorReport'

const TUNNEL = 'Failed to reach http://localhost:9999: Error: connect ECONNREFUSED 127.0.0.1:9999'
type Wire = 'up' | 'network' | 'tunnel' | 'broken'
let wire: Wire = 'up'
let client: QueryClient

const answer = () => {
  if (wire === 'network') return Promise.reject(new TypeError('Failed to fetch'))
  if (wire === 'tunnel') return Promise.resolve(new Response(TUNNEL, { status: 502, headers: { 'content-type': 'text/plain' } }))
  if (wire === 'broken') return Promise.resolve(new Response('{"error":"disk full"}', { status: 500 }))
  return Promise.resolve(new Response('{}', { status: 200 }))
}
const read = async (path: string) => apiTransport.j(await apiTransport.get(path))
const write = async (path: string) => apiTransport.j(await apiTransport.post(path, {}))
const text = (error: unknown) => (error instanceof Error ? error.message : '')

/** A panel that shows its read's own message. `said`: what it tells the notice about that read. */
function RawPanel({ path, said = true }: { path: string; said?: boolean }) {
  const q = useQuery({ queryKey: [path], queryFn: () => read(path), retry: false })
  return <ErrorNotice title={`raw ${path}`} message={text(q.error)} read={said || undefined} />
}

/** A panel that shows one fixed sentence for its failed read, with a Retry beside it. */
function FixedPanel({ path }: { path: string }) {
  const q = useQuery({ queryKey: [path], queryFn: () => read(path), retry: false })
  const message = q.isError ? `Could not load ${path}` : null
  return (
    <>
      <ErrorNotice message={message} read />
      {message && <HiddenWhileWaiting message={message} read><button type="button" onClick={() => { void q.refetch() }}>{`Again ${path}`}</button></HiddenWhileWaiting>}
    </>
  )
}

/** The three things a person does that must never fail quietly. */
function Actions() {
  const save = useMutation({ mutationFn: () => write('/api/save') })
  const [pressed, setPressed] = useState('')
  const [unsent, setUnsent] = useState('')
  return (
    <>
      <button type="button" onClick={() => { read('/api/export').catch(e => setPressed(text(e))) }}>Export</button>
      <ErrorNotice title="Export failed" message={pressed} read={false} />
      <button type="button" onClick={() => save.mutate()}>Save</button>
      <ErrorNotice title="Save failed" message={text(save.error)} />
      <button type="button" onClick={() => { write('/api/chat').catch(e => setUnsent(i18nT('pages.chatPage.send_failed_with_error', { error: text(e) }))) }}>Send</button>
      <ErrorNotice title="Not sent" message={unsent} />
    </>
  )
}

function show(ui: ReactNode) {
  return render(<QueryClientProvider client={client}><ConnectionBanner covered={false} />{ui}</QueryClientProvider>)
}
/** An answer the test holds back until it opens the gate. */
const gate = () => {
  let open = () => {}
  const opened = new Promise<void>(resolve => { open = resolve })
  return { open, opened }
}
const settle = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const press = async (name: string) => {
  fireEvent.click(screen.getByRole('button', { name }))
  await settle(1_500)
}
const alerts = () => screen.queryAllByRole('alert').map(a => a.textContent ?? '')
const banners = () => screen.queryAllByTestId('connection-banner').length
/** The gateway answers one request sent after the last failure: the outage is over. */
const comeBack = async () => {
  wire = 'up'
  await settle(1)
  await act(async () => { await noteTransportResponse('/api/health', new Response('{}', { status: 200 }), Date.now()) })
}

describe('one notice while the gateway is away', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    vi.stubGlobal('fetch', vi.fn(answer))
    client = newQueryClient()
    registerRecoverableQueryClient(client)
    wire = 'up'
  })
  afterEach(() => {
    client.clear()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it.each(['network', 'tunnel'] as const)('%s: one banner, no card, no wait line, no second Retry', async (kind) => {
    wire = kind
    show(<><RawPanel path="/api/a" /><RawPanel path="/api/b" /><FixedPanel path="/api/c" /><FixedPanel path="/api/d" /></>)
    await settle(1_500)
    expect(banners()).toBe(1)
    expect(alerts()).toEqual([])
    expect(screen.queryAllByTestId('transport-wait')).toHaveLength(0)
    expect(screen.queryAllByRole('button', { name: /^Again/ })).toHaveLength(0)
    expect(document.body.textContent).not.toContain('Failed to')
  })

  it.each(['network', 'tunnel'] as const)('%s: a failed press, a failed save and an unsent message each show under the banner', async (kind) => {
    wire = kind
    show(<><RawPanel path="/api/a" /><Actions /></>)
    await settle(1_500)
    expect(banners()).toBe(1)
    for (const name of ['Export', 'Save', 'Send']) await press(name)
    await settle(3_000)
    expect(alerts()).toHaveLength(3)
    expect(alerts()[0]).toContain('Export failed')
    expect(alerts()[1]).toContain('Save failed')
    expect(alerts()[2]).toContain('Not sent')
  })

  it('a failure from before the outage stays on screen through it, also when its Retry is pressed', async () => {
    wire = 'broken'
    show(<FixedPanel path="/api/old" />)
    await settle(1_500)
    expect(alerts()).toEqual(['Could not load /api/old'])
    wire = 'network'
    await act(async () => { await read('/api/x').catch(() => {}) })
    expect(banners()).toBe(1)
    expect(alerts()).toEqual(['Could not load /api/old'])
    // The answer takes a moment, so the card is gone while it is awaited.
    const slow = gate()
    vi.stubGlobal('fetch', vi.fn(async () => { await slow.opened; return answer() }))
    fireEvent.click(screen.getByRole('button', { name: 'Again /api/old' }))
    await settle(100)
    expect(alerts()).toEqual([])
    slow.open()
    await settle(1_500)
    expect(alerts()).toEqual(['Could not load /api/old'])
  })

  it('a notice that does not say it is a read is never hidden: a query a person asked for fails the same way', async () => {
    wire = 'network'
    show(<RawPanel path="/api/a" said={false} />)
    await settle(1_500)
    expect(banners()).toBe(1)
    expect(alerts()).toEqual(['raw /api/a Failed to fetch'])
  })

  it('a part whose code could not load while the gateway was away loads again on the return', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const load = vi.fn(() => (wire === 'up' ? Promise.resolve({ default: () => <span>part loaded</span> }) : Promise.reject(new TypeError('Importing a module script failed.'))))
    const Part = lazyRetry(load, { layout: 'block', title: () => 'No part', scope: 'test-part', read: true })
    wire = 'network'
    show(<><RawPanel path="/api/a" /><Part /></>)
    await settle(1_500)
    expect(load).toHaveBeenCalledTimes(1)
    expect(alerts()).toEqual([])
    await comeBack()
    await settle(100)
    expect(screen.getByText('part loaded')).toBeInTheDocument()
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('after the return: parts load again by themselves; what still fails shows within the wait, and what fails anew shows at once', async () => {
    // Holds data, so the return does not read it again: its failure is the outage's.
    client.setQueryData(['/api/held'], {})
    wire = 'network'
    function Page() {
      const [late, setLate] = useState(false)
      return <><FixedPanel path="/api/a" /><FixedPanel path="/api/held" /><button type="button" onClick={() => setLate(true)}>Open late</button>{late && <FixedPanel path="/api/late" />}</>
    }
    show(<Page />)
    await act(async () => { await client.refetchQueries({ queryKey: ['/api/held'] }) })
    await settle(100)
    expect(alerts()).toEqual([])
    await comeBack()
    await settle(100)
    expect(banners()).toBe(0)
    expect(alerts()).toEqual([])
    expect(client.getQueryState(['/api/a'])?.status).toBe('success')
    wire = 'broken'
    await press('Open late')
    expect(alerts()).toEqual(['Could not load /api/late'])
    await settle(OUTAGE_SETTLE_MS)
    expect(alerts()).toEqual(['Could not load /api/held', 'Could not load /api/late'])
  })

  it('a second drop inside the wait is the same outage, so its notices do not flash back', async () => {
    client.setQueryData(['/api/held'], {})
    wire = 'network'
    show(<FixedPanel path="/api/held" />)
    await act(async () => { await client.refetchQueries({ queryKey: ['/api/held'] }) })
    await settle(100)
    await comeBack()
    await settle(OUTAGE_SETTLE_MS - 1_000)
    wire = 'network'
    await act(async () => { await read('/api/x').catch(() => {}) })
    await settle(OUTAGE_SETTLE_MS)
    expect(banners()).toBe(1)
    expect(alerts()).toEqual([])
  })

  it.each(['no data', 'older data'])('with %s, a held read answered with the old refusal just after the return is read again, never shown', async (holds) => {
    if (holds === 'older data') client.setQueryData(['slow'], {}, { updatedAt: 1 })
    wire = 'tunnel'
    const first = gate()
    const second = gate()
    let reads = 0
    const drawn: string[] = []
    function Slow() {
      const q = useQuery({
        queryKey: ['slow'],
        staleTime: 1_000,
        retry: false,
        queryFn: async () => {
          const r = await apiTransport.get('/api/slow')
          reads += 1
          await (reads === 1 ? first : second).opened
          return apiTransport.j(r)
        },
      })
      drawn.push(text(q.error))
      return <><ErrorNotice message={text(q.error)} />{q.isSuccess && <span>slow loaded</span>}</>
    }
    show(<Slow />)
    await settle(1_500)
    await comeBack()
    await act(async () => { first.open() })
    // One render while the second read is out, one after it.
    await settle(10)
    expect(reads).toBe(2)
    second.open()
    await settle(100)
    expect(drawn.filter(Boolean)).toEqual([])
    expect(screen.getByText('slow loaded')).toBeInTheDocument()
  })

  it('a read that keeps failing right after the return is read again once, then says so', async () => {
    const queryFn = vi.fn(async () => { throw new TypeError('a bug, not the network') })
    function Buggy() {
      return <ErrorNotice message={text(useQuery({ queryKey: ['buggy'], retry: false, queryFn }).error)} read />
    }
    wire = 'network'
    show(<RawPanel path="/api/a" />)
    await settle(1_500)
    await comeBack()
    render(<QueryClientProvider client={client}><Buggy /></QueryClientProvider>)
    await settle(1_000)
    expect(queryFn).toHaveBeenCalledTimes(2)
    expect(alerts()).toEqual(['a bug, not the network'])
  })

  it('the socket coming back asks at once, though the shared wait has grown', async () => {
    wire = 'tunnel'
    show(<RawPanel path="/api/a" />)
    act(() => { setGatewayConnected(false) })
    await settle(20_000)
    // The clock moves on from the last failed attempt, as it does between two real events.
    await settle(500)
    wire = 'up'
    expect(getTransportOutage()!.retryAt - Date.now()).toBeGreaterThan(1_200)
    act(() => { setGatewayConnected(true) })
    await settle(1_100)
    expect(banners()).toBe(0)
  })

  it('a chat that holds messages reads as loading, not as a new chat, only while the gateway is away', async () => {
    const slots = [{ key: 'used', messages: 4 }, { key: 'new', messages: 0 }]
    const away = (key: string, shown: number) => renderHook(() => useTranscriptAway(slots, key, shown)).result.current
    show(null)
    expect(away('used', 0)).toBe(false)
    wire = 'network'
    await act(async () => { await read('/api/x').catch(() => {}) })
    expect(away('used', 0)).toBe(true)
    expect(away('used', 4)).toBe(false)
    expect(away('new', 0)).toBe(false)
  })

  it('a window with no banner (a pop-out) keeps every card', async () => {
    wire = 'network'
    render(<QueryClientProvider client={client}><RawPanel path="/api/a" /><FixedPanel path="/api/c" /></QueryClientProvider>)
    await settle(1_500)
    expect(alerts()).toEqual(['raw /api/a Failed to fetch', 'Could not load /api/c'])
  })
})

describe('whose 502 it is', () => {
  it('a body that is not JSON is a proxy; a JSON body is the gateway', () => {
    expect(transportFailureCause(502, TUNNEL)).toBe('proxy_unavailable')
    expect(transportFailureCause(502, '')).toBe('proxy_unavailable')
    expect(transportFailureCause(502, '{"error":"upstream said no"}')).toBeNull()
    expect(transportFailureCause(502, '{"message":"no code here"}')).toBeNull()
    expect(transportFailureCause(502, '["a"]')).toBeNull()
    // The gateway writes plain-text 503s itself.
    expect(transportFailureCause(503, 'could not persist UI preferences')).toBeNull()
  })

  it.each(['http://notes.apps.localhost:7000/list', '/apps/notes/list'])('an app backend\'s plain-text 502 at %s starts no outage', async (url) => {
    await noteTransportResponse(url, new Response('app backend unreachable', { status: 502 }), Date.now())
    expect(getTransportOutage()).toBeNull()
  })
})
