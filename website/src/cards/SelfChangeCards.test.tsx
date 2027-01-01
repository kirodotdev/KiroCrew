/**
 * The app, skill and plugin cards, and what every finished card shows once its Undo
 * can no longer run: no Undo button after the thing changed since the Apply, the
 * page it is managed on instead, the reason a press cannot be taken back read before
 * the press, and an undone card's earlier value as the one that holds now.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import '../api/client'
import type { Card } from '../api/cards'
import { i18nT } from '../i18n/t'
import { store as reduxStore } from '../store'
import ChangeCard from './ChangeCard'
import { CardRecordLine } from './ConversationCard'
import zh from '../i18n/locales/zh-CN.json'

const NOW = Date.UTC(2026, 0, 15, 12)
const L = (k: string, v?: Record<string, unknown>) => i18nT(`components.changeCards.${k}`, v)

const card = (over: Partial<Card> = {}): Card => ({
  id: 'c1',
  slot_key: 'slot-A',
  kind: 'hook.create',
  revision: 1,
  status: 'applied',
  risk: 'normal',
  title: 'Add hook guard',
  changes: [],
  editable: [],
  params: { name: 'guard' },
  plan: { apply: [], undo: [{ method: 'DELETE', path: '/api/hooks/guard', body: null }] },
  created_at: 1_700_000_000,
  expires_at: NOW + 3_600_000,
  ...over,
})

function mount(c: Card) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ChangeCard card={c} store={() => {}} refresh={() => {}} remove={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(() => {
  vi.useRealTimers()
})

const changedSinceApply = { code: 'changed_since_apply', message: 'changed since the apply', step: 0, op: 'undo' as const }

describe('a finished card whose Undo was refused because the thing changed', () => {
  it.each([
    ['hook.create', { name: 'guard' }, '/hooks'],
    ['schedule.update', { name: 'daily' }, '/schedule'],
    ['workflow.save', { name: 'ship' }, '/capabilities?tab=workflows'],
    ['denied_command', { pattern: 'rm' }, '/settings/security/rules'],
    ['trust.app', { name: 'radar' }, '/settings/security/apps'],
    ['app.install', { name: 'radar' }, '/apps/detail/radar'],
    ['skill.install', { provider: 'p', skill_id: 's' }, '/capabilities?tab=skills'],
  ])('%s offers no Undo and links its page', (kind, params, href) => {
    mount(card({ kind: kind as Card['kind'], params, error: changedSinceApply }))
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
    expect(screen.getByTestId('change-card-result-link').getAttribute('href')).toBe(href)
    const line = screen.getByTestId('change-card-undo-error')
    expect(line.textContent).toContain(L('refusal_changed_since_apply_linked'))
    expect(line.textContent).not.toContain(L('refusal_changed_since_apply'))
  })

  it('says to change it back on its page without saying where on the card the link sits', () => {
    // The link is above the line on a narrow card and beside it on a wide one.
    mount(card({ kind: 'hook.create', params: { name: 'guard' }, error: changedSinceApply }))
    expect(screen.getByTestId('change-card-undo-error').textContent)
      .toContain('This changed after it was applied. Change it back on its page.')
    expect(screen.getByTestId('change-card-undo-error').textContent).not.toMatch(/above|below/)
  })

  it('a kind with no page keeps the line that names its own page', () => {
    mount(card({ kind: 'setting.change', params: { path: 'chat.verbosity', value: 'brief' }, error: changedSinceApply }))
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
    expect(screen.getByTestId('change-card-undo-error').textContent).toContain(L('refusal_changed_since_apply'))
  })

  it.each([
    ['app.install', { name: 'radar' }, 'uninstall_app', 'primary_app_uninstall'],
    ['plugin.import', { name: 'notes-helper' }, 'uninstall_app', 'primary_app_uninstall'],
    ['app.uninstall', { name: 'radar' }, 'reinstall_app', 'undo_reinstall_app'],
    ['app.enable', { name: 'radar' }, 'turn_off_app', 'primary_app_disable'],
    ['app.disable', { name: 'radar' }, 'turn_on_app', 'primary_app_enable'],
    ['skill.install', { provider: 'p', skill_id: 's' }, 'remove_skill', 'primary_skill_remove'],
  ])('an applied %s card names what its Undo does', (kind, params, label, key) => {
    mount(card({ kind: kind as Card['kind'], params, undo_label: label as Card['undo_label'] }))
    expect(screen.getByTestId('change-card-undo').textContent).toBe(L(key))
    expect(L(key)).not.toBe(L('undo'))
  })

  it('names an app turned off in zh-CN with the word its Turn off button uses', () => {
    const words = zh.components.changeCards
    const off = words.primary_app_disable.replace('应用', '')
    for (const key of ['value_off', 'title_app_disable', 'result_app_off'] as const) {
      expect(words[key], key).toContain(off)
      expect(words[key], key).not.toContain('关闭')
    }
  })

  it('an applied card that can still be undone keeps its Undo', () => {
    mount(card())
    expect(screen.getByTestId('change-card-undo')).toBeTruthy()
  })
})

describe('why a card cannot be undone', () => {
  it('a pending removal says so above its buttons', () => {
    mount(card({
      kind: 'skill.remove', status: 'pending', risk: 'tighten', params: { name: 'p/s' },
      undo_unavailable_reason: 'skill_files_not_kept',
      changes: [{ field: 'skill_state', label: 'Skill', before: 'installed', after: 'removed' }],
      plan: { apply: [{ method: 'DELETE', path: '/api/skills/p/s', body: null }], undo: null },
    }))
    expect(screen.getByTestId('change-card-no-undo').textContent).toBe(L('undo_unavailable_skill_files'))
  })

  it.each([
    ['skill_files_not_kept', 'undo_unavailable_skill_files'],
    ['registry_keeps_no_earlier_version', 'undo_unavailable_no_earlier_version'],
    ['registry_offers_another_version', 'undo_unavailable_other_version'],
    ['not_from_a_registry', 'undo_unavailable_not_from_registry'],
  ])('a finished card gives %s its own line', (reason, key) => {
    mount(card({ kind: 'app.update', params: { name: 'radar' }, undo_unavailable_reason: reason, plan: { apply: [], undo: null } }))
    expect(screen.getByTestId('change-card-undo-unavailable').textContent).toBe(L(key))
  })
})

describe('the app and skill cards', () => {
  it('a skill removal card names the folder it deletes', () => {
    mount(card({
      kind: 'skill.remove', status: 'pending', risk: 'tighten', params: { name: 'pdf' },
      undo_unavailable_reason: 'skill_files_not_kept',
      changes: [
        { field: 'skill_state', label: 'Skill', before: 'installed', after: 'removed' },
        { field: 'skill_folder', label: 'Folder', after: 'skillsh/pdf' },
      ],
      plan: { apply: [{ method: 'DELETE', path: '/api/skills/skillsh/pdf', body: null }], undo: null },
    }))
    expect(screen.getByText(L('field_plugin_folder'))).toBeTruthy()
    expect(screen.getByText('skillsh/pdf')).toBeTruthy()
  })

  it('a skill install card names the skill and lists its files with what each is', () => {
    mount(card({
      kind: 'skill.install', status: 'pending', risk: 'code_exec', title: 'Install skill Fake Skill',
      params: { provider: 'skillsh', skill_id: 'owner/fake' },
      changes: [
        { field: 'skill_name', label: 'Skill', after: 'Fake Skill' },
        { field: 'description', label: 'Description', after: 'Does fake things' },
        { field: 'skill_from', label: 'Source', after: 'skills.sh: owner/fake' },
        { field: 'skill_file', label: 'scripts/a-very-long-folder-name/run.sh', after: 'added_runs_code' },
        { field: 'skill_file', label: 'SKILL.md', after: 'added' },
        { field: 'skill_more_files', label: 'More files', after: '3' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/skills/-/discover/install', body: {} }], undo: null },
    }))
    expect(screen.getByRole('heading').textContent).toBe(L('title_skill_install', { name: 'Fake Skill' }))
    const rows = screen.getByTestId('change-card-rows')
    expect(rows.textContent).toContain('Does fake things')
    expect(rows.textContent).toContain('skills.sh: owner/fake')
    const paths = within(screen.getByTestId('skill-card-file-list')).getAllByTestId('skill-card-file-path')
    expect(paths.map(p => p.textContent)).toEqual(['scripts/a-very-long-folder-name/run.sh', 'SKILL.md'])
    const tags = screen.getAllByTestId('skill-card-file-tag')
    expect(tags.map(t => t.textContent)).toEqual([L('file_added_runs_code'), L('file_added')])
    expect(tags[0].dataset.runsCode).toBe('')
    expect(screen.getByTestId('skill-card-more-files').textContent).toBe(L('skill_more_files', { formatted: '3' }))
    // The files are the body's, not rows of the shared list as well.
    expect(rows.textContent?.split('SKILL.md')).toHaveLength(2)
  })

  it('an install that trusts the app asks to let it run code here, in its consent box alone', () => {
    mount(card({
      kind: 'app.install', status: 'pending', risk: 'widen', params: { name: 'radar' },
      changes: [
        { field: 'app_state', label: 'App', before: 'not_installed', after: 'installed' },
        { field: 'app_trust', label: 'Code from', after: 'https://example.com/radar' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/apps/registry/install', body: { name: 'radar' } }], undo: null },
    }))
    const box = screen.getByTestId('change-card-risk')
    const ack = L('risk_widen_ack_run_code', { name: 'radar' })
    expect(ack).toContain('radar')
    // The code runs where the Crew runs, which a remote reader's browser is not on.
    expect(ack).toContain('the computer that runs Kiro Crew')
    // The box says it once, as the box the press waits on.
    expect(box.textContent).toBe(ack)
    expect(screen.getByTestId('change-card-widen-ack').getAttribute('aria-label')).toBe(ack)
    expect(box.textContent).not.toContain(L('risk_trust_app', { name: 'radar' }))
    expect(box.textContent).not.toContain(L('risk_widen_ack'))
    const rows = screen.getByTestId('change-card-rows').textContent ?? ''
    expect(rows).toContain(L('field_app_trust'))
    expect(rows).toContain(L('value_not_installed'))
    expect(rows).toContain(L('value_installed'))
  })

  it('a plugin import that trusts the app it makes asks the same, and its trust row is not repeated', () => {
    mount(card({
      kind: 'plugin.import', status: 'pending', risk: 'widen', params: { name: 'notes-helper' },
      changes: [
        { field: 'app_name', label: 'App', after: 'notes-helper' },
        { field: 'plugin_server', label: 'MCP server', after: 'notes: notes-mcp --stdio' },
        { field: 'app_trust', label: 'Code from', after: 'notes-helper' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/apps/import-plugin', body: {} }], undo: null },
    }))
    expect(screen.getByTestId('change-card-risk').textContent).toBe(L('risk_widen_ack_run_code', { name: 'notes-helper' }))
    const rows = screen.getByTestId('change-card-rows').textContent ?? ''
    expect(rows).not.toContain(L('field_app_trust'))
    // What the server row starts, in plain words, and the command itself as code.
    expect(rows).toContain('Starts a helper program')
    expect(rows).not.toContain('Runs this command')
    const command = screen.getByTestId('change-card-command')
    expect(command.tagName).toBe('CODE')
    expect(command.textContent).toBe('notes: notes-mcp --stdio')
  })

  it.each([
    ['a repository', [{ field: 'app_trust', label: 'Code from', after: 'https://example.com/radar' }]],
    ['no repository (a local app)', []],
  ])('a trust card with %s says what the press does and does not do, and its box what the code reaches', (_, rows) => {
    mount(card({
      kind: 'trust.app', status: 'pending', risk: 'widen', title: 'Trust app radar', params: { name: 'radar' },
      changes: [{ label: 'radar', before: 'not trusted', after: 'trusted' }, ...rows],
      plan: { apply: [{ method: 'POST', path: '/api/security/trusted-apps/radar', body: null }], undo: null },
    }))
    const ack = "Let radar's code reach my files, saved credentials and the internet"
    const box = screen.getByTestId('change-card-risk').textContent ?? ''
    expect(box).toBe("This lets radar run its own code on the computer that runs Kiro Crew. It doesn't install radar or turn it on." + ack)
    expect(screen.getByTestId('change-card-widen-ack').getAttribute('aria-label')).toBe(ack)
    // Never the generic lines.
    expect(box).not.toContain(L('risk_widen'))
    expect(box).not.toContain(L('risk_widen_ack'))
    expect(screen.getAllByTestId('change-card-after').map(el => el.textContent)).toEqual(['trusted', ...rows.map(row => row.after)])
  })

  it('names what the code reaches in the words the trust prompt uses', () => {
    const reach = /files, saved credentials and the internet/
    expect(L('risk_trust_app_ack', { name: 'radar' })).toMatch(reach)
    expect(i18nT('components.appstore.trustAppModal.capability_python')).toMatch(reach)
  })

  it('an update that moves a trust grant says what it then trusts, and its box what the code reaches', () => {
    mount(card({
      kind: 'app.update', status: 'pending', risk: 'widen', params: { name: 'radar' },
      changes: [
        { field: 'app_version', label: 'Version', before: '1.0.0', after: '1.1.0' },
        { field: 'app_trust', label: 'Code from', after: 'https://example.com/radar' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/apps/radar/update', body: {} }], undo: null },
    }))
    const box = screen.getByTestId('change-card-risk').textContent ?? ''
    expect(box).toBe(L('risk_trust_app_update', { name: 'radar' }) + L('risk_trust_app_ack', { name: 'radar' }))
    expect(box).not.toContain(L('risk_trust_app', { name: 'radar' }))
  })

  it('pending: what a card cannot take back reads in the warning box, not as a quiet line', () => {
    mount(card({
      kind: 'app.update', status: 'pending', params: { name: 'radar' }, undo_unavailable_reason: 'registry_keeps_no_earlier_version',
      changes: [{ field: 'app_version', label: 'Version', before: '1.0.0', after: '1.1.0' }],
      plan: { apply: [{ method: 'POST', path: '/api/apps/radar/update', body: {} }], undo: null },
    }))
    const line = screen.getByTestId('change-card-no-undo')
    expect(line.className).toContain('bg-warn-subtle')
    expect(line.className).not.toContain('text-muted')
  })

  it('an uninstall card words its rows in the reader’s language and its result says what it did', () => {
    mount(card({
      kind: 'app.uninstall', params: { name: 'radar' },
      changes: [
        { field: 'app_state', label: 'App', before: 'installed', after: 'removed' },
        { field: 'app_data', label: 'Its data', after: 'kept' },
      ],
      plan: { apply: [], undo: null },
    }))
    expect(screen.getByTestId('change-card-result').textContent).toContain(L('result_app_uninstalled', { name: 'radar' }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    const shown = screen.getByTestId('change-card-result-body').textContent ?? ''
    expect(shown).toContain(L('field_app_data'))
    expect(shown).toContain(L('value_kept'))
    expect(shown).toContain(L('value_removed'))
  })
})

describe('an undone card', () => {
  it.each([
    ['app.install', { name: 'radar' }, []],
    ['plugin.import', { name: 'radar-plugin' }, [{ field: 'app_name', label: 'App', after: 'radar' }]],
  ])('an undone %s says the app is uninstalled again', (kind, params, changes) => {
    mount(card({ kind: kind as Card['kind'], status: 'undone', params, changes, plan: { apply: [], undo: null } }))
    const line = screen.getByTestId('change-card-result').textContent ?? ''
    expect(line).toContain('App uninstalled: radar')
    expect(line).not.toContain('Undone')
  })

  it('an undone uninstall still reads as undone, never as the app uninstalled', () => {
    mount(card({ kind: 'app.uninstall', status: 'undone', params: { name: 'radar' }, plan: { apply: [], undo: null } }))
    const line = screen.getByTestId('change-card-result').textContent ?? ''
    expect(line).toContain('Undone: Uninstall app radar')
    expect(line).not.toContain('App uninstalled')
  })

  it('records an undone app card as undone once the store no longer holds it', () => {
    render(<CardRecordLine card={{ surface: 'change', id: 'gone', slot: 'slot-A', kind: 'app.install', title: 'Install app radar', status: 'undone' }} />)
    const line = screen.getByTestId('change-card-record').textContent
    expect(line).toBe('Undone: Install app radar')
  })

  it('reads each row as the change the Undo made, ending on the value that holds again', () => {
    mount(card({
      kind: 'schedule.update', status: 'undone', params: { name: 'daily' },
      changes: [{ field: 'message', label: 'Message', before: 'old words', after: 'new words' }],
      plan: { apply: [], undo: null },
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    const before = screen.getByTestId('change-card-before')
    const after = screen.getByTestId('change-card-after')
    expect(before.textContent).toBe('old words')
    expect(before.className).toContain('font-medium')
    expect(before.className).not.toContain('text-muted')
    // Written value first, then the one that holds again: never a struck value alone.
    expect(after.className).toContain('text-muted')
    expect(after.className).not.toContain('line-through')
    expect(after.compareDocumentPosition(before) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('leaves a row with no earlier value as a plain fact, never struck', () => {
    mount(card({
      kind: 'app.uninstall', status: 'undone', params: { name: 'radar' },
      changes: [
        { field: 'app_state', label: 'App', before: 'installed', after: 'removed' },
        { field: 'app_data', label: 'Its data', after: 'kept' },
      ],
      plan: { apply: [], undo: null },
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    const [state, data] = screen.getAllByTestId('change-card-after')
    // "removed → installed": what the Undo did, the app installed again.
    expect(state.parentElement?.textContent).toMatch(new RegExp(`^${L('value_removed')}.*${L('value_installed')}$`))
    expect(state.className).not.toContain('line-through')
    expect(data.textContent).toBe(L('value_kept'))
    expect(data.className).not.toContain('line-through')
    expect(data.className).not.toContain('text-muted')
  })

  it('an applied card still emphasises what it wrote', () => {
    mount(card({
      kind: 'schedule.update', params: { name: 'daily' },
      changes: [{ field: 'message', label: 'Message', before: 'old words', after: 'new words' }],
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect(screen.getByTestId('change-card-before').className).toContain('text-muted')
    expect(screen.getByTestId('change-card-after').className).toContain('font-medium')
  })
})
