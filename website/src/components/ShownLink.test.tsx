import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ShownLink from './ShownLink'

describe('ShownLink', () => {
  it('shows an http(s) address as a link that opens in a new tab', () => {
    render(<ShownLink url="https://a.example.com/x" testId="l" />)
    const link = screen.getByRole('link', { name: 'https://a.example.com/x' })
    expect(link).toHaveAttribute('href', 'https://a.example.com/x')
    expect(link).toHaveAttribute('target', '_blank')
  })

  it('never makes another scheme a link', () => {
    render(<ShownLink url="javascript:alert(1)" testId="l" />)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByTestId('l')).toHaveTextContent('javascript:alert(1)')
  })

  it('plain draws the address as a selectable field, never as a link', () => {
    render(<ShownLink url="https://a.example.com/x" plain testId="l" />)
    expect(screen.queryByRole('link')).toBeNull()
    const field = screen.getByTestId('l')
    expect(field.tagName).toBe('CODE')
    expect(field.className).toContain('select-all')
    expect(field.className).toContain('border')
    expect(field.className).not.toMatch(/(^|\s)underline(\s|$)/)
  })
})
