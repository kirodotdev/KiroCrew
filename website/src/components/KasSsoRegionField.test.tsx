import { useState } from 'react'
import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import KasSsoRegionField from './KasSsoRegionField'
import { portalRegion } from '../utils/portalRegion'
import rows from '../../../test/fixtures/sso_portal_regions.json'

const NAMED = 'https://ssoins-0123456789abcdef.portal.us-west-2.app.aws'
const GOVCLOUD = 'https://start.us-gov-home.awsapps.com/directory/x'

function Form({ initial = '', errorId }: { initial?: string; errorId?: string }) {
  const [url, setUrl] = useState('')
  const [region, setRegion] = useState(initial)
  return (
    <>
      <input aria-label="url" value={url} onChange={e => setUrl(e.target.value)} />
      <KasSsoRegionField startUrl={url} region={region} onRegion={setRegion} errorId={errorId} />
      <span data-testid="sent">{region}</span>
    </>
  )
}
const typeUrl = (value: string) => fireEvent.change(screen.getByLabelText('url'), { target: { value } })
const field = () => screen.getByRole('combobox', { name: 'AWS Region (optional)' })
const note = () => screen.getByRole('status')

describe('portalRegion', () => {
  // The same rows run against the gateway in test/test_kas_login_service.py.
  it.each(rows)('reads $url as the gateway does', ({ url, region, guessed }) => {
    expect(portalRegion(url)).toEqual(region ? { region, guessed } : null)
  })
})

describe('KasSsoRegionField', () => {
  it('shows the Region the URL names, says so, and leaves the field empty', () => {
    render(<Form />)
    expect(field()).toHaveTextContent('Not set')
    expect(note()).toHaveTextContent('Only if your admin gave you one.')
    expect(field()).not.toHaveAttribute('aria-describedby')
    typeUrl(NAMED)
    expect(field()).toHaveTextContent('us-west-2')
    expect(field()).toHaveAccessibleDescription("Filled in from the URL. Change it if it's wrong.")
    expect(screen.getByTestId('sent')).toBeEmptyDOMElement()
    typeUrl('https://acme.awsapps.com/start')
    expect(field()).toHaveTextContent('Not set')
  })

  it('says a GovCloud Region the URL does not name is a guess', () => {
    render(<Form />)
    typeUrl(GOVCLOUD)
    expect(field()).toHaveTextContent('us-gov-west-1')
    expect(field()).toHaveAccessibleDescription(
      'GovCloud URL, so we chose us-gov-west-1. Change it if your company uses us-gov-east-1.',
    )
  })

  it('never replaces a Region the person chose', async () => {
    render(<Form />)
    typeUrl(GOVCLOUD)
    await userEvent.click(field())
    await userEvent.click(screen.getByRole('option', { name: /us-gov-east-1/ }))
    expect(field()).toHaveTextContent('us-gov-east-1')
    expect(note()).toHaveTextContent('Only if your admin gave you one.')
    typeUrl(NAMED)
    expect(field()).toHaveTextContent('us-gov-east-1')
    expect(screen.getByTestId('sent')).toHaveTextContent('us-gov-east-1')
  })

  it('keeps a Region the form opened with', () => {
    render(<Form initial="eu-west-1" />)
    typeUrl(NAMED)
    expect(field()).toHaveTextContent('eu-west-1')
  })

  it('works by keyboard: opens, takes a Region that is not listed, and clears it again', async () => {
    render(<Form />)
    field().focus()
    await userEvent.keyboard('{Enter}')
    await userEvent.type(screen.getByPlaceholderText('Search or type a Region'), 'eu-south-9')
    expect(screen.getByRole('option')).toHaveTextContent('Use eu-south-9')
    await userEvent.keyboard('{Enter}')
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(field()).toHaveTextContent('eu-south-9')
    expect(screen.getByTestId('sent')).toHaveTextContent('eu-south-9')
    await userEvent.click(field())
    await userEvent.click(screen.getByRole('option', { name: 'Not set' }))
    expect(screen.getByTestId('sent')).toBeEmptyDOMElement()
  })

  it('points at the error that names it, after the note', () => {
    render(<><Form errorId="err" /><p id="err">Bad Region.</p></>)
    typeUrl(NAMED)
    expect(field()).toHaveAttribute('aria-invalid', 'true')
    expect(field()).toHaveAccessibleDescription("Filled in from the URL. Change it if it's wrong. Bad Region.")
  })
})
