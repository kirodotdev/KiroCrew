import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

import PortabilityTab, { IMPORT_RESULT_KEY, agentsFolderHeader, chatImportLines, importedItemCount, keptSettingsFiles, refusalText, settingsFileLabel, refusedItems, unbundledTemplates } from './PortabilityTab'
import { __resetUiPrefsSyncForTests, resumeUiPrefsSync } from '../../lib/uiPrefs'
import { i18nT } from '../../i18n/t'
import { confirmAction } from '../../test/confirmAction'

// Spied, not replaced: the tab must hand the sync back exactly when it does not
// reload, and the real pause/adopt behaviour still runs underneath.
vi.mock('../../lib/uiPrefs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/uiPrefs')>()
  return { ...actual, resumeUiPrefsSync: vi.fn(actual.resumeUiPrefsSync) }
})

describe('refusalText', () => {
  const fallback = 'Import failed.'

  it('prefers the localized fallback over a coded 5xx boilerplate message', () => {
    // What these handlers actually answer with: opaque English produced in
    // Python, which says no more than the catalog string already says.
    expect(refusalText(500, { error: 'Import failed', code: 'import_failed' }, fallback))
      .toBe(fallback)
    expect(refusalText(500, { error: 'Preview failed', code: 'preview_failed' }, fallback))
      .toBe(fallback)
  })

  it('keeps the validator detail a coded 4xx carries', () => {
    // `import_archive_invalid` reports the archive validator's own finding.
    // That prose is the whole value of the message, so it must survive.
    expect(refusalText(
      400,
      { error: 'manifest.json is missing', code: 'import_archive_invalid' },
      fallback,
    )).toBe('manifest.json is missing')
  })

  it('keeps the prose of an uncoded refusal at any status', () => {
    // No machine-readable identity means the refusal may not be from these
    // handlers at all — a proxy, an edge, a gateway — and there the message can
    // be the only detail there is.
    expect(refusalText(500, { error: 'Bad gateway' }, fallback)).toBe('Bad gateway')
    expect(refusalText(400, { error: 'nope' }, fallback)).toBe('nope')
  })

  it('falls back when the body carries no message at all', () => {
    expect(refusalText(500, {}, fallback)).toBe(fallback)
    expect(refusalText(400, { error: '' }, fallback)).toBe(fallback)
  })
})

describe('unbundledTemplates', () => {
  it('reads the header list and drops anything that is not a name', () => {
    expect(unbundledTemplates('["a", 3, "b"]')).toEqual({ names: ['a', 'b'], more: 0 })
    expect(unbundledTemplates('["a", "+12"]')).toEqual({ names: ['a'], more: 12 })
    expect(unbundledTemplates(null)).toEqual({ names: [], more: 0 })
    expect(unbundledTemplates('{not json')).toEqual({ names: [], more: 0 })
    expect(unbundledTemplates('{"a": 1}')).toEqual({ names: [], more: 0 })
  })
})

describe('agentsFolderHeader', () => {
  it('reads the folder the header names, and nothing from a malformed one', () => {
    expect(agentsFolderHeader('"/srv/kiro-home/agents"')).toBe('/srv/kiro-home/agents')
    expect(agentsFolderHeader('"~/r\\u00e9sum\\u00e9/agents"')).toBe('~/résumé/agents')
    expect(agentsFolderHeader(null)).toBe('')
    expect(agentsFolderHeader('{not json')).toBe('')
    expect(agentsFolderHeader('["/srv"]')).toBe('')
  })
})

describe('settingsFileLabel', () => {
  it('names each kept file by what it holds, and keeps an unknown name as-is', () => {
    expect(['config.json', 'config.local.json', 'ui-prefs.json', 'notification_settings.json', 'other.json'].map(settingsFileLabel))
      .toEqual(['agent and gateway settings', 'local settings overrides', 'display preferences', 'notification settings', 'other.json'])
  })
})

describe('keptSettingsFiles', () => {
  it('keeps distinct file names only, at most the four settings documents', () => {
    expect(keptSettingsFiles(['config.json', 3, '', 'config.json', 'ui-prefs.json'])).toEqual(['config.json', 'ui-prefs.json'])
    expect(keptSettingsFiles(['a', 'b', 'c', 'd', 'e'])).toEqual(['a', 'b', 'c', 'd'])
    expect(keptSettingsFiles(undefined)).toEqual([])
    expect(keptSettingsFiles({ a: 1 })).toEqual([])
  })
})

describe('refusedItems', () => {
  it('names distinct labels and counts the overflow', () => {
    expect(refusedItems(['config', 'config', 7, 'crons'])).toEqual({ names: ['config', 'crons'], more: 0 })
    const eight = Array.from({ length: 8 }, (_, i) => `item${i}`)
    expect(refusedItems(eight)).toEqual({ names: eight.slice(0, 6), more: 2 })
    expect(refusedItems(null)).toEqual({ names: [], more: 0 })
  })
})

describe('importedItemCount', () => {
  it('does not count an item the import refused', () => {
    expect(importedItemCount(['config (restored)', 'ui-prefs (skipped: not JSON)', 'notifications (SKIPPED: x)', 'crons (merged)'])).toBe(2)
    expect(importedItemCount(undefined)).toBe(0)
  })

  const REPORT_LINES = [
    'bot Ana (not whole: binding)',
    'bot Ana (notice: starting_abilities_only)',
    'bot dashboards (not carried: the archive was made before Bot stores)',
    'bots (3 more not listed)',
    'bots (failed: OSError)',
  ]

  it('does not count the per-Bot report lines the summary lists in report_items', () => {
    expect(importedItemCount(['config (restored)', ...REPORT_LINES], REPORT_LINES)).toBe(1)
  })

  it('leaves out only exact report_items entries, never an item by its wording', () => {
    // An applied item that shares an opener with a report line still counts.
    expect(importedItemCount(['sessions/x (failed: e)', 'config (restored)'], REPORT_LINES)).toBe(2)
    expect(importedItemCount(['sessions/x (failed: e)'])).toBe(1)
  })

  it('counts every item the openers do not exclude when an older backend sends no report_items', () => {
    expect(importedItemCount(['config (restored)', ...REPORT_LINES])).toBe(1 + REPORT_LINES.length)
    expect(importedItemCount(['config (restored)', 'crons (skipped: x)'], 'not a list')).toBe(1)
  })

  // Every non-applied shape portability.py emits, verbatim. Each used to be
  // counted as imported while the panel listed the same file as left untouched.
  it.each([
    'config (kept this install\'s; import with Replace to restore the archive\'s)',
    'ui-prefs (kept this install\'s; import with Replace to restore the archive\'s)',
    'config.local (not installed: a Merge never installs the overlay, which would outrank this install\'s config.json; import with Replace to restore the archive\'s)',
    'ui-prefs (nothing to restore)',
    'ui-prefs (nothing to restore; 3 unstorable entries dropped)',
    'hooks (skipped, already exists)',
    'crons (skipped: unreadable or invalid cron store)',
    'memory_stores/work (kept the existing store; the archive\'s copy was not merged into it)',
  ])('does not count an item the import left alone: %s', (item) => {
    expect(importedItemCount([item])).toBe(0)
    expect(importedItemCount(['config (restored)', item])).toBe(1)
  })

  it('counts every applied shape, including one whose note mentions a skip inside', () => {
    expect(importedItemCount([
      'full replace',
      'memory (copied)',
      'crons (merged)',
      'ui-prefs (restored; 1 unstorable entry dropped)',
      'notification-settings (restored)',
      'skills (merged, auto/ skipped)',
    ])).toBe(6)
  })
})

describe('PortabilityTab template warnings', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('names the templates an export leaves out, and still downloads', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: {
        'X-Kirocrew-Unbundled-Templates': '["reviewer", "writer", "+3"]',
        'X-Kirocrew-Agents-Folder': '"/srv/kiro-home/agents"',
      },
    })))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const warning = await screen.findByTestId('portability-export-warning')
    expect(warning.textContent).toContain('reviewer, writer, and 3 more')
    expect(warning.textContent).not.toContain('+3')
    // Exported without the box, so the box comes first and copying by hand second.
    expect(warning.textContent).toContain('To bring them, turn on “Include agent templates” and export again')
    // The folder the server reads, which KIRO_HOME can move from ~/.kiro/agents.
    expect(warning.textContent).toContain('or copy them from /srv/kiro-home/agents to the agents folder on the other machine.')
    expect(warning.textContent).not.toContain('~/.kiro/agents')
    expect(screen.getByText('Download started.')).toBeTruthy()
  })

  it('names only what a ticked export could not carry, and says to copy it by hand', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: {
        'X-Kirocrew-Unbundled-Templates': '["reviewer"]',
        'X-Kirocrew-Agents-Folder': '"/srv/kiro-home/agents"',
      },
    })))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('checkbox', { name: /include agent templates/i }))
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const warning = await screen.findByTestId('portability-export-warning')
    expect(warning.textContent).toBe(
      "This export doesn't include the agent templates your crews use: reviewer. Copy them from /srv/kiro-home/agents to the agents folder on the other machine.",
    )
  })

  it('names the installed apps an export leaves out, beside the template line', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: {
        'X-Kirocrew-Unbundled-Templates': '["reviewer"]',
        'X-Kirocrew-Unbundled-Apps': '["Minimal App", "Notes", "+2"]',
      },
    })))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const apps = await screen.findByTestId('portability-export-apps-warning')
    expect(apps.textContent).toBe(
      "This export doesn't include these apps or their data: Minimal App, Notes, and 2 more. On the other machine, install them again or turn them back on; their data stays on this one.",
    )
    expect(screen.getByTestId('portability-export-warning').textContent).toContain('reviewer')
  })

  it('does not revoke the export blob URL synchronously after the click (issue #13047)', async () => {
    // Electron turns the <a download> click into an async DownloadItem in the
    // main process; revoking the blob URL synchronously after click() tears the
    // source down before that item resolves, so no file is written. The export
    // must go through downloadBlob(), which defers the revoke (setTimeout) so
    // the revoke has NOT run by the time "Download started." is shown. Asserted
    // with real timers (no fake-clock leak): the deferred revoke is a tick away,
    // so it cannot have fired synchronously.
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), { status: 200 })))
    const revoke = vi.fn()
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = revoke
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    // The revoke is deferred, not run inline after click(): this is the fix.
    expect(revoke).not.toHaveBeenCalled()
  })

  it('names each imported crew whose template is missing, beside the success line', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : {
          ok: true,
          summary: { items: ['config (restored)'], missing_agent_templates: [{ crew: 'triage', kiro_agent: 'local-only' }] },
          agents_folder: '/srv/kiro-home/agents',
        },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const warning = await screen.findByTestId('portability-import-warning')
    expect(warning.textContent).toContain('triage \u2192 local-only')
    expect(warning.textContent).toContain('Copy the missing templates into /srv/kiro-home/agents before you use these crews.')
    expect(warning.textContent).not.toContain('~/.kiro/agents')
    expect(screen.getByText(/Import complete/)).toBeTruthy()
  })

  it('names the apps from the other machine this one has not set up, as a warning line', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['config (merged)'], missing_apps: ['Minimal App', 'Notes'], missing_apps_more: 2 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const warning = await screen.findByTestId('portability-import-warning')
    expect(warning.textContent).toBe(
      "These apps from the other machine aren't set up here: Minimal App, Notes, and 2 more. Install them again or turn them on; the archive doesn't include any app data.",
    )
    expect(screen.getByText(/Import complete/)).toBeTruthy()
  })

  it('counts the apps past the archive list on their own line, after the missing-apps one', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['config (merged)'], missing_apps: ['Notes'], missing_apps_unlisted: 1234 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const lines = screen.getAllByTestId('portability-import-warning').map(w => w.textContent)
    expect(lines).toEqual([
      "These apps from the other machine aren't set up here: Notes. Install them again or turn them on; the archive doesn't include any app data.",
      "Apps from the other machine that the archive doesn't list, so they weren't checked here: 1,234.",
    ])
  })
})

describe('PortabilityTab restoring browser settings', () => {
  const originalLocation = window.location
  let reload: ReturnType<typeof vi.fn>

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
    vi.mocked(resumeUiPrefsSync).mockClear()
    reload = vi.fn()
    Object.defineProperty(window, 'location', { configurable: true, value: { ...originalLocation, reload } })
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  async function importWith(summary: Record<string, unknown>) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary },
    ), { status: 200 })))
    const view = render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    return view
  }

  /** What the reloaded page shows: a fresh mount, with no import run on it. */
  function remount(view: ReturnType<typeof render>) {
    view.unmount()
    vi.unstubAllGlobals()
    render(<PortabilityTab />)
  }

  function carried(): { msg: string; warnings: string[]; errors?: string[] } | null {
    return JSON.parse(sessionStorage.getItem(IMPORT_RESULT_KEY) ?? 'null')
  }

  it('re-arms the host hydrate and reloads when the import restored browser settings', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    await importWith({ items: ['ui-prefs (merged)'], ui_prefs_restored: true })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(localStorage.getItem('mc-ui-prefs-synced')).toBeNull()
    expect(JSON.parse(localStorage.getItem('mc-ui-prefs-hydrate-pending') ?? 'null')).toEqual([])
    // Paused until the reload adopts the host copy: resuming would let this
    // page's values overwrite the restored ones.
    expect(resumeUiPrefsSync).not.toHaveBeenCalled()
  })

  it('keeps the success line and warnings visible without carrying or reloading when adoption fails', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      if (key === 'mc-ui-prefs-hydrate-pending') throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })

    await importWith({
      items: ['ui-prefs (restored)'],
      ui_prefs_restored: true,
      settings_kept: ['config.json'],
    })

    await waitFor(() => expect(resumeUiPrefsSync).toHaveBeenCalledTimes(1))
    expect(reload).not.toHaveBeenCalled()
    expect(carried()).toBeNull()
    expect(localStorage.getItem('mc-ui-prefs-synced')).toBe('{}')
    expect(screen.getByText('Import complete (1 item). To apply every change, restart the gateway: Settings → About → Restart gateway.')).toBeTruthy()
    expect(screen.getByTestId('portability-import-warning').textContent).toContain("This install kept its own agent and gateway settings.")
    expect(screen.queryByText('Import complete — reloading to apply your display settings…')).toBeNull()
  })

  it('reloads even with warnings to show, and shows them one per line after the reload', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    const view = await importWith({
      items: ['ui-prefs (merged)'],
      ui_prefs_restored: true,
      missing_agent_templates: [{ crew: 'triage', kiro_agent: 'local-only' }],
      settings_kept: ['config.json'],
    })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(resumeUiPrefsSync).not.toHaveBeenCalled()
    const stored = carried()
    expect(stored?.msg).toMatch(/Import complete \(1 item\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)
    expect(stored?.warnings).toHaveLength(2)
    expect(stored?.warnings[0]).toContain('triage → local-only')
    expect(stored?.warnings[1]).toContain("This install kept its own agent and gateway settings.")

    remount(view)
    expect(screen.getByText(/Import complete \(1 item\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)).toBeTruthy()
    const lines = screen.getAllByTestId('portability-import-warning')
    expect(lines).toHaveLength(2)
    expect(lines[0].textContent).toContain('triage → local-only')
    expect(lines[1].textContent).toContain("This install kept its own agent and gateway settings.")
    expect(screen.queryByText(/Reload the page/)).toBeNull()
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
  })

  it('reloads after a clean restore and shows the success line after the reload', async () => {
    const view = await importWith({ items: ['ui-prefs (merged)', 'config (merged)'], ui_prefs_restored: true })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(carried()).toEqual({ msg: expect.stringMatching(/Import complete \(2 items\)/), warnings: [], errors: [] })

    remount(view)
    expect(screen.getByText(/Import complete \(2 items\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)).toBeTruthy()
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
  })

  it('says it is reloading before the reload, not the result it carries', async () => {
    await importWith({ items: ['ui-prefs (restored)'], ui_prefs_restored: true })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(screen.getByText('Import complete — reloading to apply your display settings…')).toBeTruthy()
    expect(carried()?.msg).toMatch(/Import complete \(1 item\)\. To apply every change, restart the gateway/)
  })

  it('carries a refused item across the reload and shows it as an error', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    await importWith({ items: ['ui-prefs (restored)', 'crons (skipped: x)'], ui_prefs_restored: true, refused_merges: ['crons'] })
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(carried()?.errors).toEqual(['Some items could not be imported and were left unchanged: crons.'])
    cleanup()
    render(<PortabilityTab />)
    expect(screen.getByTestId('portability-import-refused').textContent).toContain('crons')
    expect(screen.queryAllByTestId('portability-import-warning')).toHaveLength(0)
  })

  it('shows a carried result once: a later mount starts empty', () => {
    sessionStorage.setItem(IMPORT_RESULT_KEY, JSON.stringify({ msg: 'Import complete (1 item).', warnings: ['w'] }))
    const first = render(<PortabilityTab />)
    expect(screen.getByText('Import complete (1 item).')).toBeTruthy()
    first.unmount()
    render(<PortabilityTab />)
    expect(screen.queryByText(/Import complete/)).toBeNull()
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
  })

  it('leaves the profile synced, resumes the sync and does not reload when browser settings were untouched', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    await importWith({ items: ['config (merged)'] })

    await waitFor(() => expect(resumeUiPrefsSync).toHaveBeenCalledTimes(1))
    expect(localStorage.getItem('mc-ui-prefs-synced')).toBe('{}')
    expect(localStorage.getItem('mc-ui-prefs-hydrate-pending')).toBeNull()
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
    expect(reload).not.toHaveBeenCalled()
  })

  it('shows refused items as an error and each caveat on its own warning line', async () => {
    await importWith({
      items: ['config (merged)', 'ui-prefs (skipped: the archive\'s ui-prefs.json is not valid JSON)', 'crons (merged)'],
      missing_agent_templates: [{ crew: 'triage', kiro_agent: 'local-only' }],
      refused_merges: ['ui-prefs'],
      settings_kept: ['config.json', 'config.local.json', 'notification_settings.json'],
    })
    const [missing, keptLine, ...rest] = await screen.findAllByTestId('portability-import-warning')
    expect(rest).toHaveLength(0)
    expect(missing.textContent).toContain('triage → local-only')
    // A refused item is a failure: it renders through ErrorNotice, not as a warning.
    expect(screen.getByTestId('portability-import-refused').textContent)
      .toContain('Some items could not be imported and were left unchanged: ui-prefs.')
    expect(keptLine.textContent).toBe(
      "This install kept its own agent and gateway settings, local settings overrides, and notification settings. "
      + "To use the archive's instead, change Merge to Replace next to Choose file, then import again. "
      + "Replace backs up this install first, then overwrites its settings with the archive's.",
    )
    // The refused item is not counted as imported.
    expect(screen.getByText(/Import complete \(2 items\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)).toBeTruthy()
    expect(reload).not.toHaveBeenCalled()
  })
})

describe('chatImportLines', () => {
  it('says nothing for an archive that carried no chats', () => {
    expect(chatImportLines({ items: ['config (restored)'] })).toEqual([])
  })

  it('reports added and kept chats, and the withheld ones only when there are any', () => {
    expect(chatImportLines({ sessions_added: 3, sessions_skipped_existing: 1, sessions_withheld: 0 })).toEqual([
      'Chats added: 3. Already on this install: 1.',
    ])
    expect(chatImportLines({ sessions_added: 0, sessions_skipped_existing: 0, sessions_withheld: 2 })).toEqual([
      'Chats added: 0. Already on this install: 0.',
      'Chats not imported because they are Incognito, Temporary or unreadable: 2.',
    ])
  })

  it('reports the chats whose folder this computer does not have', () => {
    expect(chatImportLines({ sessions_added: 2, sessions_skipped_existing: 0, sessions_project_cleared: 1 })).toEqual([
      'Chats added: 2. Already on this install: 0.',
      "Imported chats whose folder this computer doesn't have: 1. They open in the default workspace instead.",
    ])
  })

  it('ignores a malformed count rather than rendering it', () => {
    expect(chatImportLines({ sessions_added: '3' })).toEqual([])
    expect(chatImportLines({ sessions_added: 1, sessions_skipped_existing: -4 })).toEqual([
      'Chats added: 1. Already on this install: 0.',
    ])
  })
})

describe('PortabilityTab chat history', () => {
  afterEach(() => vi.unstubAllGlobals())

  function stubDownload(): ReturnType<typeof vi.fn> {
    const fetchMock = vi.fn(async (_url: string) => new Response(new Blob(['PK']), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    return fetchMock
  }

  it('exports without chats unless the box is ticked', async () => {
    const fetchMock = stubDownload()
    render(<PortabilityTab />)
    const box = screen.getByRole('checkbox', { name: 'Include chat history' }) as HTMLInputElement
    expect(box.checked).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/portability/export')

    fireEvent.click(box)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(fetchMock.mock.calls[1][0]).toBe('/api/portability/export?include_sessions=true')
  })

  it('explains what a chat archive holds next to the box', () => {
    render(<PortabilityTab />)
    const box = screen.getByRole('checkbox', { name: 'Include chat history' })
    // The privacy warning stays on screen, tied to the box.
    const hint = document.getElementById(box.getAttribute('aria-describedby') ?? '')
    expect(hint?.textContent).toContain('keep this archive private')
    // What the box adds sits in the info button beside it.
    const tip = box.closest('div')?.querySelector('button[aria-label="More information"]')
    expect(tip?.getAttribute('title')).toContain('Adds every chat in your Sessions list.')
    expect(tip?.getAttribute('title')).toContain('Incognito and Temporary chats are never included.')
  })

  async function preview(contents: Record<string, number>) {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(
      { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    await screen.findByText('Archive contents:')
  }

  it('labels archive file sizes with the shared byte formatter', async () => {
    await preview({ 'config.json': 2_000, 'memory.db': 1_500_000, 'crons.json': 512 })
    expect(screen.getByText(/Config: 2kB/)).toBeTruthy()
    expect(screen.getByText('Memory DB: 1.5MB')).toBeTruthy()
    expect(screen.getByText(/Crons: 512B/)).toBeTruthy()
  })

  it('shows a busy line while the chosen archive is checked, and clears it after', async () => {
    let answer: (resp: Response) => void = () => {}
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { answer = resolve })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const busy = await screen.findByTestId('portability-preview-checking')
    expect(busy.getAttribute('role')).toBe('status')
    expect(busy.textContent).toBe('Checking the archive... A large file can take a few minutes.')
    expect(input.disabled).toBe(true)
    expect((screen.getByRole('button', { name: /^import$/i }) as HTMLButtonElement).disabled).toBe(true)
    answer(new Response(JSON.stringify(
      { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: { skill_count: 1 } } },
    ), { status: 200 }))
    await screen.findByText('Archive contents:')
    expect(screen.queryByTestId('portability-preview-checking')).toBeNull()
    expect(input.disabled).toBe(false)
    expect((screen.getByRole('button', { name: /^import$/i }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('clears the busy line when the check is refused', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(
      { ok: false, error: 'manifest.json is missing', code: 'import_archive_invalid' },
    ), { status: 400 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    await screen.findByText('manifest.json is missing')
    expect(screen.queryByTestId('portability-preview-checking')).toBeNull()
    expect(input.disabled).toBe(false)
  })

  it('says when the chosen archive has no chats', async () => {
    await preview({ skill_count: 1 })
    expect(screen.getByTestId('portability-preview-no-chats').textContent)
      .toBe('This archive has no chats. To bring chats, export again with Include chat history ticked.')
  })

  async function exportWith(headers: Record<string, string>, tickChats: boolean) {
    const fetchMock = vi.fn(async () => new Response(new Blob(['PK']), { status: 200, headers }))
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    if (tickChats) fireEvent.click(screen.getByRole('checkbox', { name: 'Include chat history' }))
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    return fetchMock
  }

  it('says how many older chats an export with chats left out for size', async () => {
    const fetchMock = await exportWith({ 'X-Kirocrew-Sessions-Skipped-Size': '3' }, true)
    expect(String(fetchMock.mock.calls[0][0])).toContain('include_sessions=true')
    expect(screen.getByTestId('portability-export-chats-skipped').textContent)
      .toBe("Older chats left out because they didn't fit in this archive: 3.")
  })

  it.each([
    ['nothing was left out', { 'X-Kirocrew-Sessions-Skipped-Size': '0' }, true],
    ['the header is not a bare integer', { 'X-Kirocrew-Sessions-Skipped-Size': '3; x' }, true],
    ['the export carried no chats', { 'X-Kirocrew-Sessions-Skipped-Size': '3' }, false],
  ])('shows no left-out line when %s', async (_why, headers, tickChats) => {
    await exportWith(headers, tickChats)
    expect(screen.queryByTestId('portability-export-chats-skipped')).toBeNull()
  })

  it('counts the chats the chosen archive carries', async () => {
    await preview({ session_count: 4, sessions_withheld: 1 })
    expect(screen.queryByTestId('portability-preview-no-chats')).toBeNull()
    expect(screen.getByText('Chats: 4')).toBeTruthy()
  })

  it('reports what the import did with the chats', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: { session_count: 3 } } }
        : { ok: true, summary: { items: ['sessions (merged: 2 added, 1 already here, 0 withheld)'], sessions_added: 2, sessions_skipped_existing: 1, sessions_withheld: 0 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const line = await screen.findByTestId('portability-import-chats')
    expect(line.textContent).toBe('Chats added: 2. Already on this install: 1.')
  })
})

describe('PortabilityTab replace-import confirmation', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    __resetUiPrefsSyncForTests()
  })

  async function askToReplace() {
    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['full replace'] } },
    ), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    const view = render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i)
    const file = new File(['PK'], 'original.zip')
    fireEvent.change(input, { target: { files: [file] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect(importButton).toBeEnabled())
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Mode' }), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: 'Replace', exact: true }))
    fireEvent.click(importButton)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveAccessibleName('Import')
    const body = within(dialog).getByText(i18nT('pages.overview.portabilityTab.replace_mode_will_overwrite_existing_data_contin'), { selector: 'p' })
    expect(body).toHaveStyle({ overflowWrap: 'anywhere' })
    return { fetchMock, dialog, input, file, view }
  }

  it('does not import after cancellation', async () => {
    const { fetchMock } = await askToReplace()
    await confirmAction('Cancel')
    expect(fetchMock.mock.calls.some(([url]) => url.includes('/import'))).toBe(false)
  })

  it('imports the original file after the chosen file changes during confirmation', async () => {
    const { fetchMock, input, file } = await askToReplace()
    fireEvent.change(input, { target: { files: [new File(['NEW'], 'replacement.zip')] } })
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url.includes('/preview'))).toHaveLength(2))
    await confirmAction('Import')
    await screen.findByText(/Import complete/)
    const request = fetchMock.mock.calls.find(([url]) => url.includes('/import'))
    expect(request?.[0]).toBe('/api/portability/import?mode=replace')
    const options = (request as unknown as [string, RequestInit])[1]
    expect((options.body as FormData).get('file')).toBe(file)
  })

  it('imports with the mode and memory selection captured before confirmation', async () => {
    const { fetchMock } = await askToReplace()
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Mode' }), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: 'Merge', exact: true }))
    const memoryOnly = screen.getByRole('checkbox', { name: i18nT('pages.overview.portabilityTab.import_memory_only') })
    await waitFor(() => expect(memoryOnly).toBeEnabled())
    fireEvent.click(memoryOnly)
    expect(memoryOnly).toBeChecked()
    await confirmAction('Import')
    await screen.findByText(/Import complete/)
    expect(fetchMock.mock.calls.find(([url]) => url.includes('/import'))?.[0]).toBe('/api/portability/import?mode=replace')
  })

  it('cancels a pending replace import when its owner unmounts', async () => {
    const { fetchMock, view } = await askToReplace()
    view.unmount()
    expect(fetchMock.mock.calls.some(([url]) => url.includes('/import'))).toBe(false)
  })
})

describe('PortabilityTab Bot results', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  async function importWith(summary: Record<string, unknown>) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
  }

  const whole = { slug: 'bea', roster: 'added', binding: 'rebuilt', crewmate_file: 'written', dashboard: 'restored', reasons: [], notices: [] }

  it('shows a Bot that is not whole as a failure, and its notices, orphans and counts as caveats', async () => {
    await importWith({
      items: ['config (restored)'],
      refused_merges: ['bots'],
      bots: [
        { ...whole, bot: 'Ada', slug: 'ada', binding: 'not_rebuilt', reasons: ['no_member_id'], notices: ['rules_not_carried'] },
        { ...whole, bot: 'Bea' },
      ],
      bot_transcripts_orphaned: [{ slug: 'cid', generation: 1, candidates: [] }],
      sessions_member_withheld: 1,
      bot_dashboards_not_carried: true,
    })
    const refused = screen.getAllByTestId('portability-import-refused').map(n => n.textContent ?? '')
    expect(refused.some(t => t.includes('Bot “Ada” was imported without everything it had. Missing: DM thread link.'))).toBe(true)
    expect(refused.some(t => t.includes('Bea'))).toBe(false)
    // The per-Bot lines are the Bot report: no "left unchanged: bots" line beside them.
    expect(refused.some(t => t.includes('left unchanged'))).toBe(false)
    expect(screen.getAllByTestId('portability-import-warning').map(n => n.textContent)).toEqual([
      'The rules of Bot “Ada” were not carried. Set them again on this computer.',
      'Bot chats not imported, because their Bot was not added here, its DM thread link could not be restored, or they belong to an earlier memory setup of that Bot: cid.',
      'This archive comes from an earlier version and carries no Bot dashboards.',
    ])
  })

  it('adds no Bot line when every Bot is whole', async () => {
    await importWith({ items: ['config (restored)'], bots: [{ ...whole, bot: 'Bea', briefing: 'none' }] })
    expect(screen.queryByTestId('portability-import-refused')).toBeNull()
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
  })

  it('shows a Bot restore that failed as a whole, and does not count its item as imported', async () => {
    await importWith({
      items: ['config (restored)', 'sessions/x (failed: e)', 'bots (failed: OSError)'],
      report_items: ['bots (failed: OSError)'],
      refused_merges: ['bots'],
      bots_failed: 'OSError',
    })
    const refused = screen.getAllByTestId('portability-import-refused').map(n => n.textContent ?? '')
    expect(refused.some(t => t.includes('Bot data could not be restored: OSError.'))).toBe(true)
    expect(refused.some(t => t.includes('left unchanged'))).toBe(false)
    // config and the sessions item count; the report line does not.
    expect(screen.getByText(i18nT('pages.overview.portabilityTab.import_complete_restart_gateway', { count: 2 }))).toBeTruthy()
  })
})

describe('PortabilityTab agent file held by another Bot', () => {
  const originalLocation = window.location
  const REVIEW_PATH = '/capabilities?tab=crews&crew=Comet%20%26%20Co&pane=capabilities'
  const held = {
    bot: 'Comet & Co', slug: 'comet-co', roster: 'imported', binding: 'rebuilt', crewmate_file: 'not_written',
    dashboard: 'restored', reasons: ['held_by_other_bot'], part_reasons: { crewmate_file: 'held_by_other_bot' },
    in_roster: true, notices: [],
  }

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
    Object.defineProperty(window, 'location', { configurable: true, value: { ...originalLocation, reload: vi.fn() } })
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
    vi.unstubAllGlobals()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  /** Where the router is now, so a test reads the navigation the button made. */
  function Landed() {
    const { pathname, search } = useLocation()
    return <div data-testid="landed">{`${pathname}${search}`}</div>
  }

  function renderRouted() {
    return render(
      <MemoryRouter initialEntries={['/settings/imports']}>
        <Routes>
          <Route path="/settings/imports" element={<PortabilityTab />} />
          <Route path="/capabilities" element={<Landed />} />
        </Routes>
      </MemoryRouter>,
    )
  }

  async function importWith(summary: Record<string, unknown>) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary },
    ), { status: 200 })))
    const view = renderRouted()
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    return view
  }

  it('shows the held line with a button that opens the Bot\'s agent file for review', async () => {
    await importWith({ items: ['config (restored)'], bots: [held] })
    const notice = screen.getByTestId('portability-import-agent-file-held')
    expect(notice.textContent).toContain(
      'Bot “Comet & Co” runs on an agent file this import did not write, which was already on this computer. Check what it allows before you use this Bot.',
    )
    // It is its own notice, never one of the refused-item lines.
    expect(screen.queryByTestId('portability-import-refused')).toBeNull()
    fireEvent.click(within(notice).getByRole('button', { name: 'Review its agent file' }))
    expect((await screen.findByTestId('landed')).textContent).toBe(REVIEW_PATH)
  })

  it('carries the held Bots across the reload and still offers the review button', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    const view = await importWith({ items: ['ui-prefs (restored)'], ui_prefs_restored: true, bots: [held] })
    await waitFor(() => expect(window.location.reload).toHaveBeenCalledTimes(1))
    expect(JSON.parse(sessionStorage.getItem(IMPORT_RESULT_KEY) ?? 'null')?.held).toEqual(['Comet & Co'])
    view.unmount()
    vi.unstubAllGlobals()
    renderRouted()
    const notice = screen.getByTestId('portability-import-agent-file-held')
    fireEvent.click(within(notice).getByRole('button', { name: 'Review its agent file' }))
    expect((await screen.findByTestId('landed')).textContent).toBe(REVIEW_PATH)
  })

  it('shows the held line without the button where there is no router to navigate with', async () => {
    sessionStorage.setItem(IMPORT_RESULT_KEY, JSON.stringify({ msg: 'Import complete (1 item).', warnings: [], errors: [], held: ['Ada'] }))
    render(<PortabilityTab />)
    const notice = screen.getByTestId('portability-import-agent-file-held')
    expect(notice.textContent).toContain('Bot “Ada” runs on an agent file this import did not write')
    expect(within(notice).queryByRole('button', { name: 'Review its agent file' })).toBeNull()
  })
})
