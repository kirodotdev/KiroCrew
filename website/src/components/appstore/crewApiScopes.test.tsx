/**
 * The owner approves an App's Crew API scopes on the trust prompt and on the App page
 * after an update adds one. Each scope reads as what it lets the App do, with the scope
 * id beside it; a scope this build does not know is shown as written.
 */
import { describe, it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { CrewApiScopeList, crewApiScopeLine } from './crewApiScopes'

const INSTALLED_SCOPES = [
  'responses:write', 'conversations:read', 'instance:read', 'bots:chat', 'bots:read',
  'artifacts:read', 'artifacts:write', 'github:run',
]

describe('Crew API scope lines', () => {
  it('gives every scope an installed grant may hold a plain line', () => {
    for (const scope of INSTALLED_SCOPES) {
      const line = crewApiScopeLine(scope)
      expect(line, scope).not.toBe(scope)
      expect(line, scope).not.toMatch(/crew_api_scope_/)
    }
    expect(crewApiScopeLine('bots:chat')).toBe(i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat'))
  })

  it('shows an unknown scope as written', () => {
    expect(crewApiScopeLine('future:scope')).toBe('future:scope')
  })

  it('lists each scope as its line with the id beside it', () => {
    render(<CrewApiScopeList scopes={['bots:read', 'future:scope']} label="Waiting" testId="scopes" />)
    const rows = within(screen.getByTestId('scopes')).getAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent(crewApiScopeLine('bots:read'))
    expect(rows[0]).toHaveTextContent('bots:read')
    expect(screen.getByText('Waiting')).toBeInTheDocument()
  })

  it('renders nothing for no scope', () => {
    const { container } = render(<CrewApiScopeList scopes={[]} testId="none" />)
    expect(container).toBeEmptyDOMElement()
  })
})
