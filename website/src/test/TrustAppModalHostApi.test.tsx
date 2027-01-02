/**
 * The trust gate names the Kiro Crew endpoints an app declares in
 * `permissions.api` before the owner says yes.
 *
 * Only the entries outside the app's own namespace are listed: `/apps/<name>/...`
 * and `/api/apps/<name>/...` are admitted to the app without any declaration, so
 * naming them would ask the owner about nothing. An app that declares no other
 * path shows no such box, and the Library and the detail page build the gate's
 * target from the manifest the row or the install record carries.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, renderHook, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { callsChat, callsHostsAttach, hasOneSegmentWildcard, hostApiPaths, listedGrantsConsent, type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'
import { useAppActions } from '../pages/apps/useAppActions'
import { openLocalSourceSwitch } from '../pages/appDetailPageLocalSwitch'
import { crewApiGivenOf } from '../components/appstore/crewApiScopes'

const K = 'components.appstore.trustAppModal'

const BASE: TrustAppTarget = {
  name: 'crew-app',
  displayName: 'Crew App',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/crew-app',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget) {
  render(
    <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />,
  )
  return within(screen.getByRole('dialog'))
}

describe('hostApiPaths', () => {
  it('keeps the entries outside the app namespace, in declared order, once each', () => {
    expect(hostApiPaths('crew-app', [
      '/apps/crew-app/api', '/apps/crew-app/api/*', '/api/apps/crew-app', '/api/apps/crew-app/*',
      '/api/chat', ' /api/source/pull-request ', '/api/chat', '', 7,
    ])).toEqual(['/api/chat', '/api/source/pull-request'])
  })

  it('reads a sibling app or a raw string prefix as outside the namespace', () => {
    expect(hostApiPaths('crew-app', ['/api/apps/crew-app-two', '/apps/crew-appx', '/api/apps/crew-app*']))
      .toEqual(['/api/apps/crew-app-two', '/apps/crew-appx', '/api/apps/crew-app*'])
  })

  it('reads anything but a list as no entries', () => {
    expect(hostApiPaths('crew-app', '/api/chat')).toEqual([])
    expect(hostApiPaths('crew-app', undefined)).toEqual([])
  })
})

describe('listedGrantsConsent', () => {
  it('sends back the pods flag and the api entries the dialog lists, an exact own entry included', () => {
    expect(listedGrantsConsent('crew-app', {
      pods: true, api: ['=/api/apps/crew-app/relay', '/api/apps/crew-app/read', '/api/chat'],
    })).toEqual({ pods: ['pinnedCheckouts', 'detachedLifecycle'], api: ['=/api/apps/crew-app/relay', '/api/chat'], hosts: [], crewApi: [], crewApiBoxes: [], ownerActions: [] })
  })

  it('sends back the hosts entry only when the dialog shows the hosts box', () => {
    expect(listedGrantsConsent('crew-app', { hosts: true }).hosts).toEqual(['ownLaunches'])
    expect(listedGrantsConsent('crew-app', { hosts: 'yes' }).hosts).toEqual([])
  })

  it('sends back nothing for a flag that is not true or no permissions', () => {
    expect(listedGrantsConsent('crew-app', { pods: 'yes' })).toEqual({ pods: [], api: [], hosts: [], crewApi: [], crewApiBoxes: [], ownerActions: [] })
    expect(listedGrantsConsent('crew-app', undefined)).toEqual({ pods: [], api: [], hosts: [], crewApi: [], crewApiBoxes: [], ownerActions: [] })
  })

  it('sends back the entry of each owner action the dialog lists', () => {
    const rows = [
      { kind: 'host.attach', performer: 'core', words: '', risk: 'high', entry: 'host.attach@aa' },
      { kind: 'main.pull_build', performer: 'app', words: 'build main', risk: 'low', entry: 'main.pull_build@bb' },
      { kind: 'no.entry', performer: 'app', words: '', risk: 'low' },
    ]
    expect(listedGrantsConsent('crew-app', undefined, rows).ownerActions).toEqual(['host.attach@aa', 'main.pull_build@bb'])
  })

  it('sends back the crewApi entries the dialog lists, the Bots\' part included', () => {
    const crewApi = ['responses:write', 'turns.unattended:fs_read']
    expect(listedGrantsConsent('crew-app', { crewApi }).crewApi).toEqual(crewApi)
    expect(listedGrantsConsent('crew-app', { crewApi, members: true }).crewApi)
      .toEqual([...crewApi, 'turns.unattended.bots:fs_read'])
    expect(listedGrantsConsent('crew-app', { crewApi: 'responses:write' }).crewApi).toEqual([])
  })

  it('names each box the dialog showed, so an unticked one is sent as a decision', () => {
    const crewApi = ['bots:chat', 'chats:write']
    const unticked = listedGrantsConsent('crew-app', { crewApi }, undefined, [])
    expect(unticked.crewApi).toEqual(['bots:chat'])
    expect(unticked.crewApiBoxes).toEqual(['chats:write'])
    expect(listedGrantsConsent('crew-app', { crewApi }, undefined, ['chats:write']).crewApi).toEqual(crewApi)
    // No dialog choices: no box was shown, so none is named.
    expect(listedGrantsConsent('crew-app', { crewApi }).crewApiBoxes).toEqual([])
    // Without bots:chat the dialog offers no box for it.
    expect(listedGrantsConsent('crew-app', { crewApi: ['chats:write'] }, undefined, []).crewApiBoxes).toEqual([])
  })

  it('travels with every install that a trust card precedes', () => {
    // The gateway approves no crewApi entry on a fresh install without the card's list,
    // so a source line that sends the card's agent tools must send its grants too.
    const sources = import.meta.glob<string>(['../**/*.tsx', '../**/*.ts', '!../**/*.test.*', '!../test/**'], { eager: true, query: '?raw', import: 'default' })
    const lines = Object.entries(sources).flatMap(([file, text]) =>
      text.split('\n').filter(line => line.includes('agentToolEntries(') && !line.includes('export function')).map(line => [file, line]))
    expect(lines.length).toBeGreaterThan(0)
    for (const [file, line] of lines) expect([file, line.includes('listedGrantsConsent(')]).toEqual([file, true])
  })
})

describe('callsChat', () => {
  it('reads /api/chat and the paths below it, plain or exact, as chat', () => {
    expect(callsChat(['/api/chat'])).toBe(true)
    expect(callsChat(['/api/chat/slots/*'])).toBe(true)
    expect(callsChat(['=/api/chat'])).toBe(true)
  })

  it('reads a look-alike or another path as not chat', () => {
    expect(callsChat(['/api/chatx', '/api/source/pull-request', '/api/*'])).toBe(false)
    expect(callsChat([])).toBe(false)
  })
})

describe('callsHostsAttach', () => {
  it('reads an entry that admits the attach route, plain or exact, as attach', () => {
    expect(callsHostsAttach(['=/api/hosts/attached'])).toBe(true)
    expect(callsHostsAttach(['/api/hosts/attached'])).toBe(true)
  })

  it('reads a check-only or detach-only grant as not attach, as the gateway refuses attach to it', () => {
    expect(callsHostsAttach(['/api/hosts/attached/*/check', '/api/hosts/attached/*/detach'])).toBe(false)
  })

  it('reads an entry above the attached-host paths as attach, as the gateway admits it', () => {
    for (const entry of ['/api/hosts', '/api/hosts/*', '/api/*', '/api', '/api/host*', '/api/*/attached', '/api/*/att*', '/*']) {
      expect(callsHostsAttach([entry])).toBe(true)
    }
  })

  it('reads a look-alike or another path as not attach', () => {
    expect(callsHostsAttach(['/api/hosts/attachedx', '=/api/hosts', '/api/chat', '/api/hosts/launch', '/api/hostsx'])).toBe(false)
    expect(callsHostsAttach([])).toBe(false)
  })
})

describe('hasOneSegmentWildcard', () => {
  it('reads a `*` part before the last one as one segment', () => {
    expect(hasOneSegmentWildcard(['/api/crons/*/enable'])).toBe(true)
    expect(hasOneSegmentWildcard(['/api/chat', '/api/crons/*/history/*'])).toBe(true)
  })

  it('reads a trailing wildcard, a `*` inside a part or an exact entry as no such part', () => {
    expect(hasOneSegmentWildcard(['/api/chat/*', '/api/status*', '/api/crons/j*/enable', '=/api/crons/*/enable'])).toBe(false)
    expect(hasOneSegmentWildcard([])).toBe(false)
  })
})

describe('TrustAppModal host endpoint disclosure', () => {
  it('lists each declared host path in its own box', () => {
    const dialog = renderModal({ ...BASE, api: ['/apps/crew-app/api/*', '/api/chat'] })
    const box = within(dialog.getByTestId('trust-app-host-api'))
    expect(box.getByText(`${K}.host_api_heading`)).toBeTruthy()
    // Says in plain words what the chat path lets the app do, before the paths.
    expect(box.getByText(`${K}.host_api_chat`)).toBeTruthy()
    expect(box.getByText(`${K}.host_api_paths`)).toBeTruthy()
    expect(box.getByText('/api/chat')).toBeTruthy()
    expect(box.queryByText('/apps/crew-app/api/*')).toBeNull()
    // The three-row ceiling is still there, unchanged.
    expect(dialog.getByText(`${K}.capability_shell`)).toBeTruthy()
  })

  it('leaves the chat sentence out when no listed path is a chat path', () => {
    const dialog = renderModal({ ...BASE, api: ['/api/source/pull-request'] })
    const box = within(dialog.getByTestId('trust-app-host-api'))
    expect(box.getByText('/api/source/pull-request')).toBeTruthy()
    expect(box.queryByText(`${K}.host_api_chat`)).toBeNull()
  })

  it('says in plain words that the app may attach a machine, only for the attach entries', () => {
    const entries = ['=/api/hosts/attached', '/api/hosts/attached/*/check', '/api/hosts/attached/*/detach']
    const box = within(renderModal({ ...BASE, api: entries }).getByTestId('trust-app-host-api'))
    expect(box.getByText(`${K}.host_api_hosts_attach`)).toBeTruthy()
    expect(box.getByText('=/api/hosts/attached')).toBeTruthy()
    expect(box.queryByText(`${K}.host_api_chat`)).toBeNull()
  })

  it('leaves the attach sentence out when no listed path is an attach path', () => {
    const box = within(renderModal({ ...BASE, api: ['/api/chat'] }).getByTestId('trust-app-host-api'))
    expect(box.queryByText(`${K}.host_api_hosts_attach`)).toBeNull()
  })

  it('says in plain words what an inner `*` stands for, only when a path has one', () => {
    const narrow = within(renderModal({ ...BASE, api: ['/api/crons/*/enable'] }).getByTestId('trust-app-host-api'))
    expect(narrow.getByText('/api/crons/*/enable')).toBeTruthy()
    expect(narrow.getByText(`${K}.host_api_one_segment`)).toBeTruthy()
  })

  it('leaves the one-segment sentence out for any other path', () => {
    const dialog = renderModal({ ...BASE, api: ['/api/crons/*'] })
    expect(within(dialog.getByTestId('trust-app-host-api')).queryByText(`${K}.host_api_one_segment`)).toBeNull()
  })

  it('shows no such box when every entry is in the app namespace', () => {
    const dialog = renderModal({ ...BASE, api: ['/apps/crew-app/api', '/api/apps/crew-app/*'] })
    expect(dialog.queryByTestId('trust-app-host-api')).toBeNull()
    expect(dialog.queryByText(`${K}.host_api_heading`)).toBeNull()
  })
})

describe('trustGrants', () => {
  // Every entry point that opens the gate (Library, detail page, local-source
  // switch) spreads this helper, so the declared paths reach each of them.
  it('carries the declared paths as the manifest lists them', () => {
    expect(trustGrants({ api: ['/api/chat'] }).api).toEqual(['/api/chat'])
    expect(trustGrants(undefined).api).toBeUndefined()
  })
})

describe('useAppActions trust target', () => {
  function wrapper({ children }: { children: ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }

  function target(apps: unknown[], browseApps: unknown[]) {
    const { result, unmount } = renderHook(
      () => useAppActions({
        apps: apps as never, browseApps: browseApps as never, appsError: null, registryError: null,
        announceAppsChanged: () => {}, sources: [], registriesUnknown: false,
      }),
      { wrapper },
    )
    const value = result.current.trustTarget('crew-app')
    unmount()
    return value
  }

  it('carries the declared paths from a registry row', () => {
    const row = {
      name: 'crew-app', displayName: 'Crew App', description: '', version: '1.0.0', author: '',
      repo: '', origin: 'registry', manifest: { permissions: { api: ['/api/chat'] } },
    }
    expect(target([], [row]).api).toEqual(['/api/chat'])
  })

  it('carries the declared paths from an installed record', () => {
    const installed = {
      name: 'crew-app', displayName: 'Crew App', origin: 'registry',
      manifest: { permissions: { api: ['/api/source/pull-request'] } },
    }
    expect(target([installed], []).api).toEqual(['/api/source/pull-request'])
  })
})

describe('the enable window with chats:write the owner did not tick', () => {
  const ASKED = trustGrants({ crewApi: ['bots:chat', 'chats:write'] })

  it('lists it as not given, and never as granted', () => {
    const dialog = renderModal({ ...BASE, ...ASKED, crewApiGiven: ['bots:chat'] })
    const rows = within(dialog.getByTestId('trust-crew-api-scopes')).getAllByRole('listitem')
    expect(rows[0].textContent).not.toContain(`${K}.crew_api_not_given`)
    expect(rows[1].textContent).toContain(`${K}.crew_api_not_given`)
  })

  it('lists it as any other row once it was given', () => {
    const dialog = renderModal({ ...BASE, ...ASKED, crewApiGiven: ['bots:chat', 'chats:write'] })
    expect(dialog.getByTestId('trust-crew-api-scopes').textContent).not.toContain(`${K}.crew_api_not_given`)
  })

  it('lists nothing as not given when the dialog was not told what was given', () => {
    const dialog = renderModal({ ...BASE, ...ASKED })
    expect(dialog.getByTestId('trust-crew-api-scopes').textContent).not.toContain(`${K}.crew_api_not_given`)
  })
})

describe('what the owner already gave, in each installed App\'s dialog', () => {
  const GRANT = { crewApiGrant: { approved: ['responses:write', 'chats:write'], staged: [] } }
  const PERMISSIONS = { crewApi: ['responses:write', 'chats:write'] }

  it('travels from the Library and Discover target of an installed App', () => {
    const { result, unmount } = renderHook(
      () => useAppActions({
        apps: [{ name: 'crew-app', displayName: 'Crew App', origin: 'registry', manifest: { permissions: PERMISSIONS }, ...GRANT }] as never,
        browseApps: [], appsError: null, registryError: null, announceAppsChanged: () => {}, sources: [], registriesUnknown: false,
      }),
      { wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={new QueryClient()}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider> },
    )
    expect(result.current.trustTarget('crew-app').crewApiGiven).toEqual(['responses:write', 'chats:write'])
    unmount()
  })

  it('travels from the detail page\'s switch to the repository copy', () => {
    const openTrust = vi.fn()
    openLocalSourceSwitch({ name: 'crew-app', manifest: { permissions: PERMISSIONS }, ...GRANT } as never, 'https://git.example.test/org/crew-app', {
      openTrust, askAdded: async () => true, settle: async () => {}, setBackendRefusedMsg: () => {}, showSuccess: () => {},
    })
    expect(openTrust.mock.calls[0][0].crewApiGiven).toEqual(['responses:write', 'chats:write'])
  })

  it('is not known while the approval cannot be read', () => {
    expect(crewApiGivenOf({ approved: [], unknown: true })).toBeUndefined()
    expect(crewApiGivenOf(undefined)).toBeUndefined()
    expect(crewApiGivenOf({ approved: ['chats:write'] })).toEqual(['chats:write'])
  })
})

describe('the install dialog\'s chats:write box while confirm is on its way', () => {
  it('cannot change until the confirm settles', () => {
    const ticks = { ticked: ['chats:write'], onTick: vi.fn() }
    const app = { ...BASE, ...trustGrants({ crewApi: ['bots:chat', 'chats:write'] }) }
    const { rerender } = render(<TrustAppModal app={app} pending failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} crewApiTicks={ticks} />)
    const box = () => within(screen.getByTestId('trust-crew-api-scopes-tick-chats:write')).getByRole('checkbox')
    expect(box()).toBeDisabled()
    rerender(<TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} crewApiTicks={ticks} />)
    expect(box()).not.toBeDisabled()
  })
})
