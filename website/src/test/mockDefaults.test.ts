import { describe, it, expect, vi } from 'vitest'
import { captureMockDefaults } from './mockDefaults'

describe('captureMockDefaults', () => {
  it('puts back the persistent answer and drops what a test set', async () => {
    const holder = { load: vi.fn().mockResolvedValue('default') }
    const restore = captureMockDefaults(holder)
    holder.load.mockResolvedValue('test').mockResolvedValueOnce('queued')
    restore()
    expect(await holder.load()).toBe('default')
    expect(await holder.load()).toBe('default')
  })

  it('refuses a mock with a one-shot answer queued at capture', () => {
    const holder = { load: vi.fn().mockResolvedValue('default').mockResolvedValueOnce('once') }
    expect(() => captureMockDefaults(holder)).toThrow(/one-shot/)
  })

  it('leaves a mock it captured unchanged', async () => {
    const holder = { load: vi.fn().mockName('load').mockResolvedValue('default') }
    holder.load('early')
    captureMockDefaults(holder)
    expect(holder.load.getMockName()).toBe('load')
    expect(holder.load.mock.calls).toEqual([['early']])
    expect(await holder.load()).toBe('default')
  })
})
