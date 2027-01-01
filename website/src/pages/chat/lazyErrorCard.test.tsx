import { screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { isUnpromptedChunkError } from '../../components/unpromptedChunkLoads'
import { renderWithProviders } from '../../test/helpers'
import { ErrorCard } from './lazyErrorCard'

vi.mock('./ErrorCard', () => { throw new Error('chunk unavailable') })

it('keeps the Resume diagnosis beside Try Again when the automatic load fails', async () => {
  const error = new Error('Failed to fetch dynamically imported module: /assets/ErrorCard-AbC123.js')
  renderWithProviders(<ErrorCard content="Sign in again" resumeContent="Already signed in. Resume the turn." onContinue={() => {}} />)
  expect(screen.getByTestId('error-card-loading')).toHaveTextContent('Already signed in. Resume the turn.')
  expect(isUnpromptedChunkError(error)).toBe(true)
  expect(isUnpromptedChunkError(new Error('/assets/OtherCard-AbC123.js'))).toBe(false)

  expect(await screen.findByRole('button', { name: /try again/i })).toBeInTheDocument()
  expect(screen.getByText('Already signed in. Resume the turn.')).not.toHaveAttribute('aria-busy')
  expect(screen.queryByText('Sign in again')).toBeNull()
  expect(isUnpromptedChunkError(error)).toBe(false)
})
