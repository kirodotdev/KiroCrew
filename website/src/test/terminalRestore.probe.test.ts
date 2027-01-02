/**
 * The `terminal-enabled` query: only a successful answer is cached, so a failed
 * first probe leaves no answer (read as enabled) and a failed refetch keeps the
 * last answer; and the registry flag has exactly one writer, the probe's mirror.
 */
import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { readdirSync, readFileSync } from 'node:fs'
import * as path from 'node:path'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import { api } from '../api/client'
import { TERMINAL_PROBE_TIMEOUT_MS, useTerminalEnabledCache, useTerminalEnabledQuery } from '../hooks/useTerminalEnabled'

const wrap = (qc: QueryClient) => ({ children }: { children: ReactNode }) =>
  createElement(QueryClientProvider, { client: qc }, children)

describe('useTerminalEnabledQuery', () => {
  it('keeps a cached explicit false when a refetch fails', async () => {
    server.use(http.get('/api/terminal/sessions', () => new HttpResponse(null, { status: 500 })))
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    queryClient.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] })
    const { result } = renderHook(() => useTerminalEnabledQuery(), { wrapper: wrap(queryClient) })
    await waitFor(() => expect(result.current.isFetching).toBe(false))
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
    expect(result.current.data).toEqual({ enabled: false, sessions: [] })
  })

  it('leaves a failed first probe without an answer, which reads as enabled (default-on)', async () => {
    server.use(http.get('/api/terminal/sessions', () => new HttpResponse(null, { status: 500 })))
    const { result } = renderHook(() => useTerminalEnabledQuery(), { wrapper: wrap(new QueryClient({ defaultOptions: { queries: { retry: false } } })) })
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.data).toBeUndefined()
    expect(result.current.data?.enabled !== false).toBe(true)
  })

  it('T33: an answer whose body stalls is cut off by the deadline and fails the probe', async () => {
    const stalled = vi.spyOn(api, 'terminalSessions').mockImplementation((signal?: AbortSignal) => Promise.resolve({
      ok: true,
      status: 200,
      json: () => new Promise((_resolve, reject) => { signal?.addEventListener('abort', () => reject(signal.reason)) }),
    } as unknown as Response))
    onTestFinished(() => stalled.mockRestore())
    vi.useFakeTimers()
    onTestFinished(() => vi.useRealTimers())
    const { result } = renderHook(() => useTerminalEnabledQuery(), { wrapper: wrap(new QueryClient({ defaultOptions: { queries: { retry: false } } })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_PROBE_TIMEOUT_MS + 100) })
    vi.useRealTimers()
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error?.name).toBe('TimeoutError')
    expect(result.current.data).toBeUndefined()
  })

  it('T16: a policy lock rides the answer and survives a failed refetch', async () => {
    let calls = 0
    server.use(http.get('/api/terminal/sessions', () => {
      calls += 1
      return calls === 1
        ? HttpResponse.json({ enabled: false, locked_by_policy: true, sessions: [] })
        : new HttpResponse(null, { status: 500 })
    }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useTerminalEnabledQuery(), { wrapper: wrap(qc) })
    await waitFor(() => expect(result.current.data?.locked_by_policy).toBe(true))
    await qc.invalidateQueries({ queryKey: ['terminal-enabled'] })
    expect(calls).toBe(2)
    expect(qc.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: true, sessions: [] })
  })

  it('T16: the cache observer never fetches and follows a later write', async () => {
    let calls = 0
    server.use(http.get('/api/terminal/sessions', () => { calls += 1; return HttpResponse.json({ enabled: true }) }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useTerminalEnabledCache(), { wrapper: wrap(qc) })
    expect(result.current.data).toBeUndefined()
    act(() => { qc.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] }) })
    await waitFor(() => expect(result.current.data?.locked_by_policy).toBe(true))
    expect(calls).toBe(0)
  })

  it('the registry flag has one writer outside tests: the probe mirror', () => {
    const src = path.resolve(__dirname, '..')
    const out = readdirSync(src, { recursive: true, encoding: 'utf8' })
      .map(p => p.split('\\').join('/'))
      .filter(p => /\.tsx?$/.test(p) && !/(^|\/)test\//.test(p) && !p.includes('.test.'))
      .filter(p => readFileSync(path.join(src, p), 'utf8').includes('setTerminalEnabledFlag('))
      .sort()
    // The registry defines it; the probe is its only caller.
    expect(out).toEqual(['shell/boot/terminalRestore.ts', 'utils/terminalRegistry.ts'])
  })
})
