// A check of every server answers late. These are the things it must not undo: a server
// added or removed meanwhile, and whatever a page that has been left can no longer judge.
import { act, renderHook } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { beforeEach, expect, it, vi } from 'vitest'
import { useMcpProbeRound } from '../hooks/useMcpProbeRound'
import type { McpServer } from '../types'

const row = (name: string, status = 'ok') => ({ name, status }) as unknown as McpServer
const KEY = ['mcp-servers']
let queryClient: QueryClient
const listed = () => queryClient.getQueryData<McpServer[]>(KEY)?.map(server => `${server.name}:${server.status}`)

beforeEach(() => {
  queryClient = new QueryClient()
  queryClient.setQueryData(KEY, [row('slow', 'checking'), row('gone')])
})

it('keeps a server added while the round ran and leaves out one removed, and has the list read again', () => {
  const again = vi.spyOn(queryClient, 'invalidateQueries')
  const { result } = renderHook(() => useMcpProbeRound(queryClient))
  act(() => { result.current.start() })
  queryClient.setQueryData(KEY, [row('slow', 'checking'), row('github')])
  // The round read `gone` before it was removed.
  act(() => { result.current.writeRound([row('slow'), row('gone')]) })
  expect(listed()).toEqual(['slow:ok', 'github:ok'])
  expect(again).toHaveBeenCalledWith({ queryKey: KEY })
})

it('drops a server the round no longer found', () => {
  const { result } = renderHook(() => useMcpProbeRound(queryClient))
  act(() => { result.current.start() })
  act(() => { result.current.writeRound([row('slow')]) })
  expect(listed()).toEqual(['slow:ok'])
})

it('paints nothing once its page was left, and has the list read again', () => {
  const { result, unmount } = renderHook(() => useMcpProbeRound(queryClient))
  act(() => { result.current.start() })
  unmount()
  queryClient.setQueryData(KEY, [row('slow', 'retried')])
  const again = vi.spyOn(queryClient, 'invalidateQueries')
  result.current.writeRound([row('slow', 'error')])
  expect(listed()).toEqual(['slow:retried'])
  expect(again).toHaveBeenCalledWith({ queryKey: KEY })
})

it('leaves the row of a server checked elsewhere since, once the page that asked was left', () => {
  const { result, unmount } = renderHook(() => useMcpProbeRound(queryClient))
  const startedIn = result.current.current()
  unmount()
  queryClient.setQueryData(KEY, [row('slow')])
  const again = vi.spyOn(queryClient, 'invalidateQueries')
  result.current.writeOne(row('slow', 'error'), startedIn)
  expect(listed()).toEqual(['slow:ok'])
  expect(again).toHaveBeenCalledWith({ queryKey: KEY })
})
