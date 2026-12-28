import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

const { copyToClipboard } = vi.hoisted(() => ({ copyToClipboard: vi.fn() }))
vi.mock('../../utils/clipboard', () => ({ copyToClipboard, copyCode: vi.fn() }))

import { CopyButton, CopyField } from './copyBlocks'

describe.each([
  ['the field', <CopyField key="f" value="example-token" label="Copy token" />],
  ['the button', <CopyButton key="b" value="example-token" label="Copy token" />],
])('%s that copies a token shown once', (_name, control) => {
  it('says that a copy failed, until one works', async () => {
    render(control)
    copyToClipboard.mockResolvedValueOnce(false)
    fireEvent.click(screen.getByRole('button', { name: 'Copy token' }))
    expect(await screen.findByTestId('webhook-copy-failed')).toHaveTextContent('Select the text and copy it')
    copyToClipboard.mockResolvedValueOnce(true)
    fireEvent.click(screen.getByRole('button', { name: 'Copy token' }))
    await waitFor(() => expect(screen.queryByTestId('webhook-copy-failed')).toBeNull())
    expect(copyToClipboard).toHaveBeenLastCalledWith('example-token')
  })
})
