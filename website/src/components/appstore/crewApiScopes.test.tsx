/**
 * The owner approves an App's Crew API scopes on the trust prompt and on the App page
 * after an update adds one. Each scope reads as what it lets the App do, with the scope
 * id beside it; a scope this build does not know is shown as written.
 */
import { describe, it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { CrewApiScopeList, crewApiInstallEntries, crewApiScopeLine } from './crewApiScopes'

const INSTALLED_SCOPES = [
  'responses:write', 'conversations:read', 'instance:read', 'bots:chat', 'bots:read',
  'artifacts:read', 'artifacts:write', 'github:run', 'bots:create',
]

describe('Crew API scope lines', () => {
  it('gives every scope an installed grant may hold a plain line', () => {
    for (const scope of INSTALLED_SCOPES) {
      const line = crewApiScopeLine(scope)
      expect(line, scope).not.toBe(scope)
      expect(line, scope).not.toMatch(/crew_api_scope_/)
    }
    expect(crewApiScopeLine('bots:chat')).toBe(i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat', { card: i18nT('pages.appDetailPage.bots_title') }))
  })

  it('says what an unattended built-in does, in plain words', () => {
    const line = crewApiScopeLine('turns.unattended:fs_read')
    const action = i18nT('components.appstore.trustAppModal.crew_api_unattended_fs_read')
    expect(line).toBe(i18nT('components.appstore.trustAppModal.crew_api_unattended_line', { action }))
    expect(line).toContain(action)
    expect(line).not.toMatch(/crew_api_unattended_/)
    expect(crewApiScopeLine('turns.unattended:')).toBe('turns.unattended:')
  })

  it('names an MCP tool and the add-on it comes from', () => {
    const line = crewApiScopeLine('turns.unattended:@tracker/list_issues')
    expect(line).toBe(i18nT('components.appstore.trustAppModal.crew_api_unattended_line', {
      action: i18nT('components.appstore.trustAppModal.crew_api_unattended_mcp', { tool: 'list_issues', server: 'tracker' }),
    }))
    expect(line).toContain('list_issues')
    expect(line).toContain('tracker')
  })

  it('names a built-in it has no words for by its id', () => {
    const line = crewApiScopeLine('turns.unattended:introspect')
    expect(line).toContain('introspect')
    expect(line).not.toMatch(/crew_api_unattended_/)
  })

  it('has words for every built-in the gateway accepts', () => {
    for (const tool of ['fs_read', 'fs_write', 'execute_bash', 'grep', 'glob', 'web_fetch', 'web_search', 'use_aws', 'code', 'use_subagent', 'knowledge']) {
      const fallback = i18nT('components.appstore.trustAppModal.crew_api_unattended_line', {
        action: i18nT('components.appstore.trustAppModal.crew_api_unattended_other', { tool }),
      })
      expect(crewApiScopeLine(`turns.unattended:${tool}`), tool).not.toBe(fallback)
    }
  })

  it('says without asking you once per row', () => {
    for (const tool of ['fs_read', 'execute_bash', '@tracker/list_issues', 'introspect']) {
      const line = crewApiScopeLine(`turns.unattended:${tool}`)
      expect(line.split('without asking you').length - 1, tool).toBe(1)
    }
  })

  it('says apart what runs unasked in work the App gives its own Bots', () => {
    const line = crewApiScopeLine('turns.unattended.bots:fs_read')
    const action = i18nT('components.appstore.trustAppModal.crew_api_unattended_fs_read')
    expect(line).toBe(i18nT('components.appstore.trustAppModal.crew_api_unattended_bots_line', { action }))
    expect(line).not.toBe(crewApiScopeLine('turns.unattended:fs_read'))
    expect(line.split('without asking you').length - 1).toBe(1)
  })

  it('does not say every call of a ticked Bot asks once a tool runs unasked', () => {
    const line = (scopes: string[], approved?: string[]) => {
      const { unmount } = render(<CrewApiScopeList scopes={scopes} approved={approved} testId="scopes" />)
      const text = within(screen.getByTestId('scopes')).getAllByRole('listitem')[0].textContent || ''
      unmount()
      return text
    }
    expect(line(['bots:chat'])).toContain('each call waiting for your answer')
    for (const text of [line(['bots:chat', 'turns.unattended.bots:fs_read']), line(['bots:chat'], ['turns.unattended:fs_read'])]) {
      expect(text).toContain("Give work to the Bots you tick under “Bots this app can reach” on this App's page")
      expect(text).not.toContain('waiting for your answer')
      expect(text).toContain('Tools this App may use without asking run without asking there too')
    }
  })

  it('lists the tools again for the Bots of an App that has its own', () => {
    const declared = ['bots:chat', 'turns.unattended:fs_read']
    expect(crewApiInstallEntries(declared, false)).toEqual(declared)
    expect(crewApiInstallEntries(declared, true)).toEqual([...declared, 'turns.unattended.bots:fs_read'])
  })

  it('shows an unknown scope as written', () => {
    expect(crewApiScopeLine('future:scope')).toBe('future:scope')
  })

  it('shows a scope or tool named like an object property as written, not as the property', () => {
    // A publisher writes these; none is a scope or built-in this build knows.
    for (const name of ['__proto__', 'constructor', 'toString', 'hasOwnProperty']) {
      expect(crewApiScopeLine(name)).toBe(name)
      expect(crewApiScopeLine(`turns.unattended:${name}`)).toBe(
        i18nT('components.appstore.trustAppModal.crew_api_unattended_line', {
          action: i18nT('components.appstore.trustAppModal.crew_api_unattended_other', { tool: name }),
        }),
      )
    }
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
