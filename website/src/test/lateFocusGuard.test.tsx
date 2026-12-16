/**
 * integration/setup.ts fails a test that ends with a focus move it scheduled
 * still pending on an animation frame or a zero-delay timer, because that move
 * would land in the next test. These cases drive the exact settle the per-test
 * hook runs, and pin the menu mocks, whose focus restore runs two frames after a
 * row is chosen.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { settleLateFocusCallbacks } from '../../integration/setup'
import * as ContextMenu from '../../integration/__mocks__/@radix-ui/react-context-menu'
import * as DropdownMenu from '../../integration/__mocks__/@radix-ui/react-dropdown-menu'

describe('late focus callback guard', () => {
  let input: HTMLInputElement
  beforeEach(() => {
    input = document.createElement('input')
    input.setAttribute('aria-label', 'Late target')
    document.body.append(input)
  })
  afterEach(() => { input.remove() })

  it('reports a frame callback that focuses an element', async () => {
    requestAnimationFrame(() => input.focus())
    const calls = await settleLateFocusCallbacks()
    expect(calls).toHaveLength(1)
    expect(calls[0]).toMatch(/^focus\(\) on <input "Late target">/)
    expect(input).toHaveFocus()
  })

  it('reports a blur scheduled two frames later', async () => {
    input.focus()
    requestAnimationFrame(() => requestAnimationFrame(() => input.blur()))
    const calls = await settleLateFocusCallbacks()
    expect(calls).toHaveLength(1)
    expect(calls[0]).toMatch(/^blur\(\) on <input "Late target">/)
  })

  it('reports a zero-delay timer that focuses an element', async () => {
    setTimeout(() => input.focus(), 0)
    const calls = await settleLateFocusCallbacks()
    expect(calls).toHaveLength(1)
    expect(calls[0]).toMatch(/^focus\(\) on <input "Late target">/)
  })

  it('runs pending callbacks that move no focus and reports nothing', async () => {
    const ran: string[] = []
    requestAnimationFrame(() => ran.push('frame'))
    setTimeout(() => ran.push('timer'), 0)
    expect(await settleLateFocusCallbacks()).toEqual([])
    expect(ran.sort()).toEqual(['frame', 'timer'])
  })

  it('ignores a cancelled frame and a cleared timer', async () => {
    cancelAnimationFrame(requestAnimationFrame(() => input.focus()))
    clearTimeout(setTimeout(() => input.focus(), 0))
    expect(await settleLateFocusCallbacks()).toEqual([])
    expect(input).not.toHaveFocus()
  })

  it('ignores a focus move the test made itself', async () => {
    input.focus()
    expect(await settleLateFocusCallbacks()).toEqual([])
  })

  it('leaves frames on a fake clock to that clock', async () => {
    vi.useFakeTimers()
    try {
      requestAnimationFrame(() => input.focus())
      expect(await settleLateFocusCallbacks()).toEqual([])
      expect(input).not.toHaveFocus()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('menu mock focus restore', () => {
  function renderDropdown() {
    return render(
      <DropdownMenu.Root>
        <DropdownMenu.Trigger>Open</DropdownMenu.Trigger>
        <DropdownMenu.Content><DropdownMenu.Item>Pick</DropdownMenu.Item></DropdownMenu.Content>
      </DropdownMenu.Root>,
    )
  }
  function renderContextMenu() {
    return render(
      <ContextMenu.Root>
        <ContextMenu.Trigger asChild><button>Area</button></ContextMenu.Trigger>
        <ContextMenu.Content><ContextMenu.Item>Pick</ContextMenu.Item></ContextMenu.Content>
      </ContextMenu.Root>,
    )
  }

  it('a dropdown row still hands focus back to its trigger while the menu is mounted', async () => {
    renderDropdown()
    fireEvent.click(screen.getByRole('button', { name: 'Open' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pick' }))
    const calls = await settleLateFocusCallbacks()
    expect(calls.some((call) => call.startsWith('focus() on <button>'))).toBe(true)
    expect(screen.getByRole('button', { name: 'Open' })).toHaveFocus()
  })

  it('a dropdown unmounted before its restore frames leaves nothing behind', async () => {
    const { unmount } = renderDropdown()
    fireEvent.click(screen.getByRole('button', { name: 'Open' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pick' }))
    unmount()
    expect(await settleLateFocusCallbacks()).toEqual([])
  })

  it('a context menu row still hands focus back to its trigger while the menu is mounted', async () => {
    renderContextMenu()
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Area' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pick' }))
    const calls = await settleLateFocusCallbacks()
    expect(calls.some((call) => call.startsWith('focus() on <button>'))).toBe(true)
    expect(screen.getByRole('button', { name: 'Area' })).toHaveFocus()
  })

  it('a context menu unmounted before its restore frames leaves nothing behind', async () => {
    const { unmount } = renderContextMenu()
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Area' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pick' }))
    unmount()
    expect(await settleLateFocusCallbacks()).toEqual([])
  })
})
