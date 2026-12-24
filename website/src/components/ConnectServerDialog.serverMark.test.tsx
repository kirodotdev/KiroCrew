import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { ServerMark } from './ConnectServerDialog'

describe('ServerMark', () => {
  it('draws the initial of the server name', () => {
    const { container } = render(<ServerMark name="acme Crews" />)
    expect(container.textContent).toBe('A')
  })
})
