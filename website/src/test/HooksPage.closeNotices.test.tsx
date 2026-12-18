/**
 * Every failure notice on the Hooks page, and the rescan result line, closes for this
 * page view: closing hides it, a new failure (or a new rescan) shows it again, and a
 * fresh mount carries nothing over. The Retry and Rescan buttons stay when a notice
 * closes: they are the page's own controls.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

let hooksFail = true
let providerFail = false
let unsentFail = false
let rescanResult: 'ok' | 'not-applied' | 'throw' = 'ok'

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      // The Bots roster the page names bots from.
      if (prop === 'members') return vi.fn(async () => ({ members: [] }))
      if (prop === 'hooks') {
        return vi.fn(async () => {
          if (hooksFail) throw new Error('gateway unreachable')
          return { hooks: [] }
        })
      }
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: true },
    labels: { hooksSection: 'Provider hooks', configFile: '~/.kiro/agents/kirocrew.json' },
    fetchProviderHooks: async () => {
      if (providerFail) throw new Error('provider read failed')
      return {}
    },
    fetchUnsentProviderHooks: async () => {
      if (unsentFail) throw new Error('unsent read failed')
      return []
    },
    rescanProviderHooks: async () => {
      if (rescanResult === 'throw') throw new Error('rescan broke')
      return rescanResult === 'ok'
    },
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const dismiss = () => i18nT('app.dismiss')
const closeIn = (el: HTMLElement) => fireEvent.click(within(el).getAllByRole('button', { name: dismiss() })[0])

beforeEach(() => {
  hooksFail = true
  providerFail = false
  unsentFail = false
  rescanResult = 'ok'
  localStorage.clear()
})

describe('hooks page — failure notices close for this page view', () => {
  it('the hooks list read failure closes, Retry stays, a new failure shows again', async () => {
    const view = renderPage()
    const notice = await screen.findByTestId('hooks-error')
    closeIn(notice)
    expect(screen.queryByTestId('hooks-error')).toBeNull()
    // The list is still missing, so Retry keeps one line that says what failed.
    expect(screen.getByTestId('read-failure-closed').textContent).toContain(i18nT('pages.hooksPage.failed_to_load', { section: i18nT('pages.hooksPage.hooks') }))
    // It is a notice, not plain text, and the main read keeps its blocking weight.
    expect(screen.getByTestId('read-failure-closed').closest('[role="alert"]')).toBeTruthy()
    const retry = screen.getByRole('button', { name: i18nT('pages.hooksPage.retry') })
    fireEvent.click(retry)
    expect(await screen.findByTestId('hooks-error')).toBeTruthy()
    // Nothing is kept anywhere: a fresh mount whose read succeeds shows no notice.
    view.unmount()
    hooksFail = false
    renderPage()
    await screen.findByText(i18nT('pages.hooksPage.no_hooks_yet'))
    expect(screen.queryByTestId('hooks-error')).toBeNull()
    expect(localStorage.length).toBe(0)
  })

  it('the provider hooks read failure closes, Retry stays, a new failure shows again', async () => {
    hooksFail = false
    providerFail = true
    renderPage()
    const title = i18nT('pages.hooksPage.failed_to_load', { section: 'Provider hooks' })
    const notice = (await screen.findByText(title)).closest('[role="alert"], [data-testid]') as HTMLElement
    closeIn(notice.parentElement as HTMLElement)
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(screen.getByTestId('read-failure-closed').textContent).toContain(title)
    const retries = screen.getAllByRole('button', { name: i18nT('pages.hooksPage.retry') })
    fireEvent.click(retries[retries.length - 1])
    expect(await screen.findByRole('alert')).toBeTruthy()
  })

  it('the unsent hooks read failure closes, Retry stays, a new failure shows again', async () => {
    hooksFail = false
    unsentFail = true
    renderPage()
    const box = await screen.findByTestId('unsent-hooks-error')
    const title = i18nT('pages.hooksPage.failed_to_load_unsent')
    await within(box).findByText(title)
    closeIn(box)
    await waitFor(() => expect(within(box).queryByRole('alert')).toBeNull())
    expect(within(box).getByTestId('read-failure-closed').textContent).toContain(title)
    fireEvent.click(within(box).getByRole('button', { name: i18nT('pages.hooksPage.retry') }))
    expect(await within(screen.getByTestId('unsent-hooks-error')).findByRole('alert')).toBeTruthy()
  })

  it.each([
    ['ok', 'rescan-done'],
    ['not-applied', 'rescan-not-applied'],
    ['throw', 'rescan-failed'],
  ] as const)('the rescan line for %s closes, Rescan stays, the next rescan shows it again', async (result, testId) => {
    hooksFail = false
    rescanResult = result
    const view = renderPage()
    const rescan = await screen.findByRole('button', { name: i18nT('pages.hooksPage.rescan') })
    fireEvent.click(rescan)
    const line = await screen.findByTestId(testId)
    closeIn(line)
    expect(screen.queryByTestId(testId)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.rescan') }))
    expect(await screen.findByTestId(testId)).toBeTruthy()
    view.unmount()
    renderPage()
    await screen.findByRole('button', { name: i18nT('pages.hooksPage.rescan') })
    expect(screen.queryByTestId(testId)).toBeNull()
  })
})
