/**
 * One unreachable gateway is one notice: N panels whose reads failed the same
 * way show one ConnectionBanner and a quiet wait line each, with no
 * "Ask the agent" anywhere, and their own cards come back once it ends.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import ConnectionBanner from '../components/ConnectionBanner'
import ErrorNotice, { HiddenWhileWaiting } from '../components/ErrorNotice'
import { friendlyErrText } from '../api/apiError'
import { getTransportOutage, noteTransportRejection, noteTransportResponse } from '../api/transportHealth'
import { noteGatewayRestart } from '../lib/gatewayRestart'

const RELAY_429 = '{"reason":"rate_limited","message":"Too many requests. Slow down."}'
const PANELS = ['Could not load folders', 'Could not load board columns', 'Folder order could not be read', 'Could not load the milestones']
const ASK = /ask the agent/i
// Pinned, so the banner's "Trying again in 30" cannot drift to 29 on a slow runner.
const NOW = new Date('2026-01-01T00:00:00Z').getTime()

/** What a read the relay refused carries: its cause, then the waiting sentence. */
const readMessage = () => `${friendlyErrText(429, RELAY_429)} Waiting for your Crew to answer.`

function Page() {
  return (
    <>
      <ConnectionBanner covered={false} />
      {PANELS.map(title => <ErrorNotice key={title} title={title} message={readMessage()} askAgent />)}
      <ErrorNotice title="Save failed" message="Name is already taken." askAgent />
      {/* A write the relay refused carries only its cause, so it keeps its card. */}
      <ErrorNotice title="Could not rename" message={friendlyErrText(429, RELAY_429)} />
    </>
  )
}

const relayRefusal = async (path: string) => {
  await act(async () => {
    await noteTransportResponse(path, new Response(RELAY_429, { status: 429, headers: { 'Retry-After': '30' } }), NOW)
  })
}

describe('ConnectionBanner', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('without an outage every panel keeps its own card and hand-off', () => {
    render(<Page />)
    expect(screen.queryByTestId('connection-banner')).toBeNull()
    expect(screen.getAllByRole('alert')).toHaveLength(PANELS.length + 2)
    expect(screen.getAllByRole('button', { name: ASK })).toHaveLength(PANELS.length + 1)
  })

  it.each([[true, 'Restarting…'], [false, 'The network connection to your Crew dropped.']])('names a restart this tab asked for (%s)', async (asked, said) => {
    if (asked) noteGatewayRestart(NOW)
    render(<ConnectionBanner covered={false} />)
    await act(async () => { noteTransportRejection('/api/sessions', new TypeError('Failed to fetch'), NOW) })
    expect(screen.getByTestId('connection-banner')).toHaveTextContent(said)
  })

  it('N failing panels yield one banner naming the relay, a wait line each, and no hand-off', async () => {
    render(<Page />)
    for (const p of PANELS) await relayRefusal(`/api/${p.length}`)
    expect(screen.getAllByTestId('connection-banner')).toHaveLength(1)
    const banner = screen.getByTestId('connection-banner')
    expect(banner.textContent).toContain("Can't reach your Crew right now")
    expect(banner.textContent).toContain('Kiro relay')
    expect(banner.textContent).toMatch(/Trying again in 30/)
    expect(screen.getAllByTestId('transport-wait')).toHaveLength(PANELS.length)
    // The failures that are not the outage keep their cards, the refused write
    // included; the hand-off is gone everywhere.
    const cards = screen.getAllByRole('alert').map(a => a.textContent ?? '')
    expect(cards).toHaveLength(2)
    expect(cards[0]).toContain('Name is already taken.')
    expect(cards[1]).toContain('Could not rename')
    expect(cards[1]).toContain('Kiro relay')
    expect(screen.queryAllByRole('button', { name: ASK })).toHaveLength(0)
    expect(screen.getByRole('button', { name: 'Retry now' })).toBeTruthy()
  })

  it('a later answer ends it and the cards return', async () => {
    render(<Page />)
    await relayRefusal('/api/a')
    expect(getTransportOutage()).not.toBeNull()
    // Sent after the refusal was received, as a probe is.
    const sentLater = NOW + 1_000
    await act(async () => {
      await noteTransportResponse('/api/b', new Response('{}', { status: 200 }), sentLater)
    })
    expect(screen.queryByTestId('connection-banner')).toBeNull()
    expect(screen.queryAllByTestId('transport-wait')).toHaveLength(0)
  })

  it("a page's Retry beside a waiting notice leaves with its card and comes back with it", async () => {
    render(
      <>
        <ConnectionBanner covered={false} />
        <ErrorNotice title="Could not load people" message={readMessage()} />
        <HiddenWhileWaiting message={readMessage()}><button type="button">Try again</button></HiddenWhileWaiting>
        <ErrorNotice title="Save failed" message="Name is already taken." />
        <HiddenWhileWaiting message="Name is already taken."><button type="button">Save again</button></HiddenWhileWaiting>
      </>,
    )
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy()
    await relayRefusal('/api/people')
    expect(screen.getByTestId('transport-wait')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Save again' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry now' })).toBeTruthy()
    await act(async () => {
      await noteTransportResponse('/api/b', new Response('{}', { status: 200 }), NOW + 1_000)
    })
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy()
  })

  it('a window with no banner (a pop-out) keeps each card, without the hand-off', async () => {
    render(<ErrorNotice title="Could not load the artifact" message={readMessage()} askAgent />)
    await relayRefusal('/api/artifacts/a')
    expect(screen.queryAllByTestId('transport-wait')).toHaveLength(0)
    expect(screen.getByRole('alert').textContent).toContain('Kiro relay')
    expect(screen.queryAllByRole('button', { name: ASK })).toHaveLength(0)
  })

  it('an empty-body 503 stays a banner, and a notice naming the same status keeps its card', async () => {
    render(
      <>
        <ConnectionBanner covered={false} />
        <ErrorNotice title="Could not load folders" message="HTTP 503" />
      </>,
    )
    await act(async () => {
      await noteTransportResponse('/api/a', new Response('', { status: 503 }), NOW)
    })
    const banner = screen.getByTestId('connection-banner')
    expect(banner.textContent).toContain('A server in front of your Crew answered HTTP 503.')
    expect(screen.queryAllByTestId('transport-wait')).toHaveLength(0)
    expect(screen.getByRole('alert').textContent).toContain('HTTP 503')
  })

  it('a network outage keeps each card its hand-off', async () => {
    render(<Page />)
    act(() => {
      noteTransportRejection('/api/a', new TypeError('Failed to fetch'), NOW)
    })
    expect(screen.getByTestId('connection-banner').textContent).toContain('network connection')
    expect(screen.getAllByRole('button', { name: ASK })).toHaveLength(PANELS.length + 1)
  })

  it('stays out of the way while the shell offline cover is up', async () => {
    render(<ConnectionBanner covered />)
    await relayRefusal('/api/a')
    expect(screen.queryByTestId('connection-banner')).toBeNull()
  })
})
