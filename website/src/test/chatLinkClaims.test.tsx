/**
 * `useClaimChatLinks` through the hover card's link bridge: the bridge is the
 * real `useFrameLinkBridge` with `claimChatLink` as its claim, as
 * `LinkPreviewLayer` wires it, and the page sits under the context AppHost sets.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { useRef } from 'react'

import { ChatLinkClaimContext, claimChatLink, useClaimChatLinks, type ChatLinkClaim } from '../app-sdk/chatLinkClaims'
import { checkEntry, focusEntry, frameInputs, hostInput, useFrameLinkBridge } from '../hooks/useFrameLinkBridge'
import { OPEN_MESSAGE_TYPE } from '../hooks/useFrameOpenLink'
import { setInternalNavHandler } from '../utils/internalNav'

const KEY = 'chat-4242-1797000000'
const CHAT_LINK = `/chat?sid=${KEY}`

function Card({ frame, open, gesture = () => true }: {
  frame: HTMLIFrameElement
  open: (url: string) => void
  gesture?: (frame: HTMLIFrameElement) => boolean
}) {
  const ref = useRef<HTMLIFrameElement | null>(frame)
  return <>{useFrameLinkBridge([ref], open, gesture, () => true, undefined, undefined, claimChatLink)}</>
}

function Page({ claim, id = 'page' }: { claim: ChatLinkClaim | null; id?: string }) {
  const on = useClaimChatLinks(claim)
  return <span data-testid={id}>{on ? 'claiming' : 'not claiming'}</span>
}

function OnScreen({ allowed = true, children }: { allowed?: boolean; children: React.ReactNode }) {
  return <ChatLinkClaimContext.Provider value={allowed}>{children}</ChatLinkClaimContext.Provider>
}

function fakeFrame(): HTMLIFrameElement {
  return { contentWindow: {} as Window, blur: vi.fn() } as unknown as HTMLIFrameElement
}

function click(frame: HTMLIFrameElement, url: string, tab = false) {
  const event = new MessageEvent('message', { data: { type: OPEN_MESSAGE_TYPE, url, ...(tab ? { tab } : {}) } })
  Object.defineProperty(event, 'source', { value: frame.contentWindow })
  act(() => { window.dispatchEvent(event) })
}

let navigate: ReturnType<typeof vi.fn>
let open: ReturnType<typeof vi.fn>
let uninstall: () => void

beforeEach(() => {
  hostInput.lastAt = -Infinity
  frameInputs.clear()
  focusEntry.frame = null
  focusEntry.pointer = null
  focusEntry.pointerAt = -Infinity
  checkEntry()
  navigate = vi.fn()
  open = vi.fn()
  uninstall = setInternalNavHandler({ origins: [], open: navigate })
})

afterEach(() => {
  uninstall()
  vi.restoreAllMocks()
})

describe('a hover card chat link with a page that claims', () => {
  it('hands the page the session key and keeps the window where it is', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    expect(screen.getByTestId('page').textContent).toBe('claiming')
    click(frame, CHAT_LINK)
    expect(claim).toHaveBeenCalledExactlyOnceWith(KEY)
    expect(navigate).not.toHaveBeenCalled()
    expect(open).not.toHaveBeenCalled()
  })

  it('reads the key from a titled chat link the navigator accepts', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, `${window.location.origin}/chat/Release-notes?sid=${KEY}`)
    expect(claim).toHaveBeenCalledExactlyOnceWith(KEY)
    expect(navigate).not.toHaveBeenCalled()
  })

  it('never hands the page a URL, and is not asked for any other link', () => {
    const claim = vi.fn((_key: string) => true)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, '/schedule?job=nightly')
    click(frame, '/chat')
    click(frame, `/chat?sid=${KEY}&slot=${KEY}`)
    click(frame, `https://example.com/chat?sid=${KEY}`)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledWith('/schedule?job=nightly')
    expect(navigate).toHaveBeenCalledWith('/chat')
    click(frame, CHAT_LINK)
    for (const [arg] of claim.mock.calls) {
      expect(arg).toBe(KEY)
      expect(arg).not.toContain('/')
    }
  })

  it('asks the newest claim first and stops at the first that takes it', () => {
    const older = vi.fn(() => true)
    const newer = vi.fn(() => true)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={older} id="a" /><Page claim={newer} id="b" /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK)
    expect(newer).toHaveBeenCalledOnce()
    expect(older).not.toHaveBeenCalled()
  })
})

describe('a hover card chat link the page does not take', () => {
  it('opens in place when the claim returns false', () => {
    const claim = vi.fn(() => false)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK)
    expect(claim).toHaveBeenCalledOnce()
    expect(navigate).toHaveBeenCalledExactlyOnceWith(CHAT_LINK)
  })

  it('opens in place when the claim returns a truthy value that is not true', () => {
    const claim = vi.fn(() => 'yes' as unknown as boolean)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK)
    expect(navigate).toHaveBeenCalledExactlyOnceWith(CHAT_LINK)
  })

  it('opens in place, and asks the next claim, when a claim throws', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const older = vi.fn(() => false)
    const frame = fakeFrame()
    const throwing = () => { throw new Error('app bug') }
    render(<><OnScreen><Page claim={older} id="a" /><Page claim={throwing} id="b" /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK)
    expect(older).toHaveBeenCalledOnce()
    expect(warn).toHaveBeenCalledOnce()
    expect(navigate).toHaveBeenCalledExactlyOnceWith(CHAT_LINK)
  })

  it('opens in place when no page claims', () => {
    const frame = fakeFrame()
    render(<Card frame={frame} open={open} />)
    click(frame, CHAT_LINK)
    expect(navigate).toHaveBeenCalledExactlyOnceWith(CHAT_LINK)
    expect(open).not.toHaveBeenCalled()
  })

  it('skips the claim for a click that asks for a new tab', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK, true)
    expect(claim).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalledExactlyOnceWith(`${window.location.origin}${CHAT_LINK}`)
  })

  it('skips the claim without a click in the card', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} gesture={() => false} /></>)
    click(frame, CHAT_LINK)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('stops claiming once the page unmounts', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    const { rerender } = render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    rerender(<><OnScreen>{null}</OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledExactlyOnceWith(CHAT_LINK)
  })

  it('stops claiming once the page passes null', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    const { rerender } = render(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    rerender(<><OnScreen><Page claim={null} /></OnScreen><Card frame={frame} open={open} /></>)
    expect(screen.getByTestId('page').textContent).toBe('not claiming')
    click(frame, CHAT_LINK)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledExactlyOnceWith(CHAT_LINK)
  })

  it('does not claim on a surface that is not the routed page on screen, or once it hides', () => {
    const claim = vi.fn(() => true)
    const frame = fakeFrame()
    const { rerender } = render(<><OnScreen allowed={false}><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    expect(screen.getByTestId('page').textContent).toBe('not claiming')
    click(frame, CHAT_LINK)
    expect(claim).not.toHaveBeenCalled()
    rerender(<><OnScreen><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    rerender(<><OnScreen allowed={false}><Page claim={claim} /></OnScreen><Card frame={frame} open={open} /></>)
    click(frame, CHAT_LINK)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledTimes(2)
  })

  it('takes nothing where no in-app navigator is installed', () => {
    uninstall()
    const claim = vi.fn(() => true)
    render(<OnScreen><Page claim={claim} /></OnScreen>)
    expect(claimChatLink(`${window.location.origin}${CHAT_LINK}`)).toBe(false)
    expect(claim).not.toHaveBeenCalled()
  })
})
