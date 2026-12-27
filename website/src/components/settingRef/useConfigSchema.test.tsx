/**
 * useConfigSchema — the `requiresRestart` flag must survive the wire mapping.
 *
 * The backend OMITS the key for every field that hot-reloads, so the mapper has
 * to keep "absent" and "false" both meaning live; only an explicit `true`
 * reaches the UI as a restart hint.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { PropsWithChildren } from 'react'
import { useConfigSchema, useConfigSchemaQuery } from './useConfigSchema'
import { isPermissionRefusal } from '../../api/apiError'

const ENTRIES = [
  { path: 'dashboard.url', type: 'string', requiresRestart: true },
  { path: 'session.pool_size', type: 'integer' },
  { path: 'session.timeout_secs', type: 'integer', requiresRestart: false },
]

function wrapper({ children }: PropsWithChildren) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

describe('useConfigSchema', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ entries: ENTRIES }),
    })) as unknown as typeof fetch)
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('maps requiresRestart only when the backend sent true', async () => {
    const { result } = renderHook(() => useConfigSchema(), { wrapper })
    await waitFor(() => expect(result.current).toBeInstanceOf(Map))
    const map = result.current!
    expect(map.get('dashboard.url')?.requiresRestart).toBe(true)
    expect(map.get('session.pool_size')?.requiresRestart).toBeUndefined()
    expect(map.get('session.timeout_secs')?.requiresRestart).toBeUndefined()
  })

  it('reports an owner-only refusal as a permission refusal, with its count of settled failures', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      JSON.stringify({ error: 'Only the dashboard owner can read the settings schema.', code: 'owner_only' }),
      { status: 403, headers: { 'Content-Type': 'application/json' } },
    )) as unknown as typeof fetch)
    const { result } = renderHook(() => useConfigSchemaQuery(), { wrapper })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    expect(result.current.schema).toBeUndefined()
    expect(isPermissionRefusal(result.current.error)).toBe(true)
    expect(result.current.errorUpdateCount).toBe(1)
  })
})
