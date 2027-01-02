/**
 * The owner approves an App's Crew API scopes on the trust prompt and on the App page
 * after an update adds one. Each scope reads as what it lets the App do, with the scope
 * id beside it; a scope this build does not know is shown as written.
 */
import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { i18next } from '../../i18n/all'
import { i18nT } from '../../i18n/t'
import { CrewApiScopeList, crewApiInstallEntries, crewApiScopeLine, withTickedScopes } from './crewApiScopes'
import { permissionLines } from './permissionDescriptions'

const INSTALLED_SCOPES = [
  'responses:write', 'conversations:read', 'instance:read', 'bots:chat', 'bots:read',
  'artifacts:read', 'artifacts:write', 'chats:write', 'github:run', 'bots:create',
]

describe('a scope the owner ticks', () => {
  it('shows chats:write with an unticked box, and the other scopes as plain lines', () => {
    const onTick = vi.fn()
    render(<CrewApiScopeList scopes={['bots:chat', 'chats:write']} testId="scopes" ticks={{ ticked: [], onTick }} />)
    const box = within(screen.getByTestId('scopes-tick-chats:write')).getByRole('checkbox')
    expect(box).not.toBeChecked()
    expect(screen.queryByTestId('scopes-tick-bots:chat')).toBeNull()
    expect(screen.getByTestId('scopes-tick-chats:write')).toHaveTextContent(crewApiScopeLine('chats:write'))
    fireEvent.click(box)
    expect(onTick).toHaveBeenCalledWith('chats:write', true)
  })

  it('marks the box the owner chooses optional and every other row required', () => {
    render(<CrewApiScopeList scopes={['bots:chat', 'chats:write']} testId="scopes" ticks={{ ticked: [], onTick: vi.fn() }} />)
    const required = screen.getByTestId('scopes-required-bots:chat')
    expect(required).toHaveTextContent(i18nT('components.appstore.trustAppModal.crew_api_required'))
    const fixed = within(required).getByRole('checkbox')
    expect(fixed).toBeChecked()
    expect(fixed).toBeDisabled()
    expect(screen.getByTestId('scopes-tick-chats:write')).toHaveTextContent(i18nT('components.appstore.trustAppModal.crew_api_optional'))
    expect(screen.queryByTestId('scopes-required-chats:write')).toBeNull()
  })

  it('marks a scope that was not given on its own row', () => {
    render(<CrewApiScopeList scopes={['bots:chat', 'chats:write']} testId="scopes" notGiven={['chats:write']} />)
    const rows = within(screen.getByTestId('scopes')).getAllByRole('listitem')
    expect(rows[1]).toHaveTextContent(i18nT('components.appstore.trustAppModal.crew_api_not_given'))
    expect(rows[0]).not.toHaveTextContent(i18nT('components.appstore.trustAppModal.crew_api_not_given'))
    expect(screen.queryByRole('checkbox')).toBeNull()
  })

  it('marks nothing when every listed scope was given', () => {
    render(<CrewApiScopeList scopes={['bots:chat']} testId="scopes" notGiven={['chats:write']} />)
    expect(screen.getByTestId('scopes')).not.toHaveTextContent(i18nT('components.appstore.trustAppModal.crew_api_not_given'))
  })

  it('keeps the box as it is while locked', () => {
    const onTick = vi.fn()
    render(<CrewApiScopeList scopes={['chats:write']} testId="scopes" ticks={{ ticked: ['chats:write'], onTick }} locked />)
    const box = within(screen.getByTestId('scopes-tick-chats:write')).getByRole('checkbox')
    expect(box).toBeDisabled()
    fireEvent.click(box)
    expect(onTick).not.toHaveBeenCalled()
    expect(box).toBeChecked()
  })

  it('shows no box where the owner does not choose', () => {
    render(<CrewApiScopeList scopes={['chats:write']} testId="plain" />)
    expect(screen.queryByRole('checkbox')).toBeNull()
  })

  it('sends chats:write only when it is ticked', () => {
    const entries = ['responses:write', 'chats:write']
    expect(withTickedScopes(entries, [])).toEqual(['responses:write'])
    expect(withTickedScopes(entries, ['chats:write'])).toEqual(entries)
  })

  it('says each tool call waits, and says it differently when tools run unasked', () => {
    expect(crewApiScopeLine('chats:write')).not.toBe(crewApiScopeLine('chats:write', true))
  })
})

describe('the chats:write line for an App that may make Bots', () => {
  const OWN: Record<string, string> = { en: 'and Bots it makes', 'zh-CN': '也能用它自己创建的 Bot', de: 'die sie selbst erstellt' }
  afterEach(async () => { await act(async () => { await i18next.changeLanguage('en') }) })

  for (const lang of Object.keys(OWN)) {
    it(`names the Bots it makes only beside bots:create (${lang})`, async () => {
      await act(async () => { await i18next.changeLanguage(lang) })
      const line = (scopes: string[], approved: string[] = []) => {
        const { unmount } = render(<CrewApiScopeList scopes={scopes} approved={approved} testId="s" />)
        const text = within(screen.getByTestId('s')).getAllByRole('listitem').find(li => li.textContent?.includes('chats:write'))?.textContent ?? ''
        unmount()
        return text
      }
      expect(line(['bots:chat', 'chats:write'])).not.toContain(OWN[lang])
      expect(line(['bots:chat', 'chats:write', 'bots:create'])).toContain(OWN[lang])
      // An update that stages chats:write beside a bots:create given before.
      expect(line(['chats:write'], ['bots:chat', 'bots:create'])).toContain(OWN[lang])
      expect(line(['bots:chat', 'chats:write', 'bots:create', 'turns.unattended:fs_read'])).toContain(OWN[lang])
      expect(permissionLines('crewApi', ['bots:chat', 'chats:write', 'bots:create'], 'x')?.join('\n')).toContain(OWN[lang])
      expect(permissionLines('crewApi', ['bots:chat', 'chats:write'], 'x')?.join('\n')).not.toContain(OWN[lang])
    })
  }
})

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

  it('offers chats:write only beside bots:chat, which its chats run a Bot with', () => {
    expect(crewApiInstallEntries(['responses:write', 'chats:write'], false)).toEqual(['responses:write'])
    expect(crewApiInstallEntries(['bots:chat', 'chats:write'], false)).toEqual(['bots:chat', 'chats:write'])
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
