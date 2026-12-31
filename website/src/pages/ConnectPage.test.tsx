/**
 * The `/connect/<provider>?n=<nonce>` page and its renderer seam
 * (`components/connectRenderers.tsx`).
 */
import { describe, it, expect, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation, useNavigate, type NavigateFunction } from 'react-router-dom'
import ConnectPage from './ConnectPage'
import {
  getConnectRenderer,
  isConnectNonce,
  isConnectProvider,
  registerConnectRenderer,
} from '../components/connectRenderers'

const NONCE = 'ccn_4Qm8aZ0x9Yb7Kc6Ld5Me4Nf3Og2Ph1Q'
const NONCE_B = 'ccn_Bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
const NONCE_C = 'ccn_Ccccccccccccccccccccccccccccccc'
const NO_HANDLER = /can't open this link/
const LINK_USED = /already used or is incomplete/

let navigateTo: NavigateFunction | undefined

function Where() {
  const location = useLocation()
  navigateTo = useNavigate()
  return <div data-testid="where">{location.pathname + location.search}</div>
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/connect/:provider" element={<><ConnectPage /><Where /></>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('connectRenderers seam', () => {
  it('registers nothing of its own: a fresh registry draws no provider', async () => {
    vi.resetModules()
    const fresh = await import('../components/connectRenderers')
    expect(fresh.getConnectRenderer('notes-app')).toBeUndefined()
  })

  it('a registered provider is what the page draws', () => {
    const Comp = () => null
    registerConnectRenderer({ kind: 'seam-test-new', component: Comp })
    expect(getConnectRenderer('seam-test-new')?.component).toBe(Comp)
  })

  it('refuses a kind no connect link can name', () => {
    for (const kind of ['', ' padded ', 'Upper', 'a--b', 'a_b', 'p'.repeat(65), 7 as unknown as string]) {
      expect(() => registerConnectRenderer({ kind, component: () => null })).toThrow(/kebab-case provider/)
    }
  })

  it('throws on a duplicate kind in dev/test; the first renderer keeps it', () => {
    const first = () => null
    registerConnectRenderer({ kind: 'seam-test-dup', component: first })
    expect(() => registerConnectRenderer({ kind: 'seam-test-dup', component: () => null })).toThrow(
      /already has a renderer/,
    )
    expect(getConnectRenderer('seam-test-dup')?.component).toBe(first)
  })

  it('checks the same grammar as the desktop resolver', () => {
    expect(isConnectProvider('p'.repeat(64))).toBe(true)
    expect(isConnectProvider('p'.repeat(65))).toBe(false)
    expect(isConnectNonce('a'.repeat(16))).toBe(true)
    expect(isConnectNonce('a'.repeat(15))).toBe(false)
    expect(isConnectNonce('a'.repeat(129))).toBe(false)
    expect(isConnectNonce('aaaaaaaa.aaaaaaaa')).toBe(false)
  })
})

describe('ConnectPage', () => {
  it('draws the registered provider with the nonce, then drops the nonce from the address', async () => {
    const seen: string[] = []
    registerConnectRenderer({
      kind: 'seam-test-page',
      component: ({ nonce }) => {
        seen.push(nonce)
        return <div>provider body</div>
      },
    })
    renderAt(`/connect/seam-test-page?n=${NONCE}`)
    expect(screen.getByText('provider body')).toBeTruthy()
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/connect/seam-test-page'))
    expect(screen.getByText('provider body')).toBeTruthy()
    expect(new Set(seen)).toEqual(new Set([NONCE]))
  })

  it('takes the nonce from each link that arrives while the page is open', async () => {
    const seenP: string[] = []
    const seenQ: string[] = []
    registerConnectRenderer({
      kind: 'seam-test-next-p',
      component: ({ nonce }) => {
        seenP.push(nonce)
        return <div>p body {nonce}</div>
      },
    })
    registerConnectRenderer({
      kind: 'seam-test-next-q',
      component: ({ nonce }) => {
        seenQ.push(nonce)
        return <div>q body {nonce}</div>
      },
    })
    renderAt(`/connect/seam-test-next-p?n=${NONCE}`)
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/connect/seam-test-next-p'))
    act(() => navigateTo!(`/connect/seam-test-next-p?n=${NONCE_B}`))
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/connect/seam-test-next-p'))
    expect(screen.getByText(`p body ${NONCE_B}`)).toBeTruthy()
    act(() => navigateTo!(`/connect/seam-test-next-q?n=${NONCE_C}`))
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/connect/seam-test-next-q'))
    expect(screen.getByText(`q body ${NONCE_C}`)).toBeTruthy()
    expect(new Set(seenP)).toEqual(new Set([NONCE, NONCE_B]))
    expect(new Set(seenQ)).toEqual(new Set([NONCE_C]))
  })

  it('says so for a provider nothing in this build draws', () => {
    renderAt(`/connect/seam-test-unregistered?n=${NONCE}`)
    expect(screen.getByText(NO_HANDLER)).toBeTruthy()
  })

  it('says the link was used, and draws no provider body, when a registered provider has no valid nonce', () => {
    registerConnectRenderer({ kind: 'seam-test-bad-nonce', component: () => <div>must not draw</div> })
    for (const path of [
      // a refresh after the nonce was dropped from the address
      '/connect/seam-test-bad-nonce',
      '/connect/seam-test-bad-nonce?n=short',
      `/connect/seam-test-bad-nonce?n=${NONCE}.x`,
      `/connect/seam-test-bad-nonce?n=${NONCE}&n=${NONCE_B}`,
    ]) {
      const { unmount } = renderAt(path)
      expect(screen.getByText(LINK_USED)).toBeTruthy()
      expect(screen.queryByText(NO_HANDLER)).toBeNull()
      expect(screen.queryByText('must not draw')).toBeNull()
      unmount()
    }
  })
})
