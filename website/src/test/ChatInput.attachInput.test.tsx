// The composer's hidden file input exists only for a host that takes files.
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { defaultProps } from './ChatInputTestUtils'

describe('the composer file input', () => {
  it('is there for a host with an upload handler', () => {
    // Given: a host that takes files
    // When: its composer renders
    renderWithProviders(<ChatInput {...defaultProps} onUploadFiles={vi.fn()} />)
    // Then: the hidden input the attach controls open is there
    expect(screen.getAllByLabelText('Attach files').some(el => el.tagName === 'INPUT')).toBe(true)
  })

  it('is absent for a host with none, so it is no tab stop and takes no file', () => {
    // Given: a host with no upload handler (a workflow step's composer)
    // When: its composer renders
    const { container } = renderWithProviders(<ChatInput {...defaultProps} onUploadFiles={undefined} />)
    // Then: no file input is rendered
    expect(container.querySelector('input[type="file"]')).toBeNull()
  })
})
