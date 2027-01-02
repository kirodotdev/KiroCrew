import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import RejectDropdown from '../components/RejectDropdown'
import { i18nT } from '../i18n/t'

const BOX = () => i18nT('components.rejectDropdown.reason_placeholder')
const REMEMBER = () => i18nT('components.rejectDropdown.remember_this')
const once = () => screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Reject once'))!

async function openMenu(props: Partial<Parameters<typeof RejectDropdown>[0]> = {}) {
  const onAction = vi.fn()
  render(<RejectDropdown takesReason lessonCall="git push origin main" onAction={onAction} {...props} />)
  fireEvent.keyDown(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }), { key: 'Enter' })
  await screen.findByRole('menu')
  return { onAction, box: screen.getByRole('textbox', { name: BOX() }) }
}

describe('RejectDropdown Remember this', () => {
  it('is offered only beside the reason box of a surface that names its call', async () => {
    render(<RejectDropdown takesReason onAction={vi.fn()} />)
    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }), { key: 'Enter' })
    await screen.findByRole('menu')
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
  })

  it('stays off until there is a reason to keep', async () => {
    const { box } = await openMenu()
    const remember = screen.getByRole('checkbox', { name: REMEMBER() })
    expect(remember).toBeDisabled()
    fireEvent.change(box, { target: { value: 'push to a feature branch' } })
    expect(remember).toBeEnabled()
    expect(remember).not.toBeChecked()
  })

  it('sends the lesson with the rejection when ticked', async () => {
    const { box, onAction } = await openMenu()
    fireEvent.change(box, { target: { value: ' push to a feature branch ' } })
    fireEvent.click(screen.getByRole('checkbox', { name: REMEMBER() }))
    fireEvent.click(once())
    expect(onAction).toHaveBeenCalledWith('rejected_once', 'push to a feature branch', 'Rejected "git push origin main": push to a feature branch')
  })

  it('keeps a sent draft for the same menu, then drops it when dismissed', async () => {
    const { box, onAction } = await openMenu()
    fireEvent.change(box, { target: { value: 'push to a feature branch' } })
    fireEvent.click(screen.getByRole('checkbox', { name: REMEMBER() }))
    fireEvent.click(once())
    expect(onAction).toHaveBeenCalledWith('rejected_once', 'push to a feature branch', 'Rejected "git push origin main": push to a feature branch')
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())

    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }), { key: 'Enter' })
    const kept = await screen.findByRole('textbox', { name: BOX() })
    expect(kept).toHaveValue('push to a feature branch')
    expect(screen.getByRole('checkbox', { name: REMEMBER() })).toBeChecked()
    fireEvent.keyDown(kept, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())

    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }), { key: 'Enter' })
    expect(await screen.findByRole('textbox', { name: BOX() })).toHaveValue('')
    expect(screen.getByRole('checkbox', { name: REMEMBER() })).not.toBeChecked()
  })

  it('keeps the two-argument call when nothing is ticked', async () => {
    const { box, onAction } = await openMenu()
    fireEvent.change(box, { target: { value: 'not now' } })
    fireEvent.click(once())
    expect(onAction).toHaveBeenCalledWith('rejected_once', 'not now')
    expect(onAction.mock.calls[0]).toHaveLength(2)
  })

  it('is disabled, and says why, when the lesson would pass the lessons cap', async () => {
    const { box } = await openMenu()
    fireEvent.change(box, { target: { value: 'r'.repeat(600) } })
    expect(screen.getByRole('checkbox', { name: REMEMBER() })).toBeDisabled()
    expect(screen.getByText(i18nT('components.rejectDropdown.remember_too_long'))).toBeInTheDocument()
  })

  it('drops a tick left in a closed menu', async () => {
    const { box, onAction } = await openMenu()
    fireEvent.change(box, { target: { value: 'stale' } })
    fireEvent.click(screen.getByRole('checkbox', { name: REMEMBER() }))
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }), { key: 'Enter' })
    fireEvent.change(await screen.findByRole('textbox', { name: BOX() }), { target: { value: 'fresh' } })
    expect(screen.getByRole('checkbox', { name: REMEMBER() })).not.toBeChecked()
    fireEvent.click(once())
    expect(onAction).toHaveBeenCalledWith('rejected_once', 'fresh')
  })

  it('is reachable by keyboard between the box and the first choice', async () => {
    const { box } = await openMenu()
    fireEvent.change(box, { target: { value: 'why' } })
    const remember = screen.getByRole('checkbox', { name: REMEMBER() })
    box.focus()
    fireEvent.keyDown(box, { key: 'ArrowDown' })
    expect(remember).toHaveFocus()
    fireEvent.keyDown(remember, { key: 'ArrowDown' })
    expect(once()).toHaveFocus()
    fireEvent.keyDown(once(), { key: 'ArrowUp' })
    expect(remember).toHaveFocus()
    fireEvent.keyDown(remember, { key: 'ArrowUp' })
    expect(box).toHaveFocus()
  })

  it('offers only Reject once on a surface without a batch', async () => {
    await openMenu({ batch: false })
    expect(screen.getAllByRole('menuitem')).toHaveLength(1)
    expect(once()).toBeInTheDocument()
  })
})
