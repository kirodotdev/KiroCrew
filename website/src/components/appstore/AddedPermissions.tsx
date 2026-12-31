/**
 * What a new version of an app gains at once, one box or line per permission, in the
 * trust prompt's own words. Shown before an Update, and inside the trust prompt when
 * that update needs trust as well, so one yes covers both. A permission this page has
 * no words for is shown by its manifest name, never left out.
 */
import type { ReactNode } from 'react'
import { Cpu, EyeOff, MessagesSquare, Monitor, Plug, Webhook, type LucideIcon } from 'lucide-react'

import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { memoryAccessLabel } from './memoryAccessLabel'
import type { AddedPermissionSet } from './updateAsk'

const CODE = 'max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text'

function Box({ Icon, heading, children }: { Icon: LucideIcon; heading: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3">
      <div className="flex items-center gap-2 font-semibold text-text">
        <Icon size={14} className="shrink-0" />
        <span>{heading}</span>
      </div>
      {children}
    </div>
  )
}

const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [])

type Item = Record<string, unknown>
const items = (value: unknown): Item[] => (Array.isArray(value) ? value.filter((v): v is Item => !!v && typeof v === 'object') : [])

const line = (text: string) => <p className="text-text leading-relaxed">{text}</p>

function Named({ names, children }: { names: string[]; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1">
      {names.map(name => <code key={name} className={CODE}>{name}</code>)}
      {children}
    </div>
  )
}

/** What a window is, in the trust prompt's words. */
function windowLine({ kind, displays }: Item): string {
  switch (kind) {
    case 'overlay':
      return displays === 'all'
        ? i18nT('components.appstore.trustAppModal.desktop_spans_displays')
        : i18nT('components.appstore.trustAppModal.desktop_overlay')
    case 'panel': return i18nT('components.appstore.trustAppModal.desktop_panel')
    case 'background': return i18nT('components.appstore.trustAppModal.desktop_background')
  }
  return String(kind ?? '')
}

const PLATFORMS = ['macos', 'windows', 'linux']
const platformName = (platform: string) => (platform === 'macos' ? 'macOS' : platform.charAt(0).toUpperCase() + platform.slice(1))
const KEY_NAMES = { mac: 'Cmd', other: 'Ctrl', any: 'Cmd/Ctrl' } as const

/** Electron's key names as the keyboard has them, on *platform* or on any. */
const pressed = (keys: unknown, platform?: string): string => String(keys)
  .replace(/CommandOrControl|CmdOrCtrl/g, platform === 'macos' ? KEY_NAMES.mac : platform ? KEY_NAMES.other : KEY_NAMES.any)
  .replace(/\bCommand\b/g, KEY_NAMES.mac)
  .replace(/\bControl\b/g, KEY_NAMES.other)

/** The keys a shortcut takes, with the platforms they are for where those differ. */
function shortcutKeys({ accelerator, platformAccelerators }: Item): string[] {
  const own = platformAccelerators && typeof platformAccelerators === 'object' ? platformAccelerators as Item : {}
  if (Object.keys(own).length === 0) return [pressed(accelerator)]
  const platforms = new Map<string, string[]>()
  for (const platform of PLATFORMS) {
    const keys = pressed(own[platform] ?? accelerator, platform)
    platforms.set(keys, [...(platforms.get(keys) ?? []), platformName(platform)])
  }
  return [...platforms].map(([keys, names]) => `${names.join(', ')}: ${keys}`)
}

/** The windows and shortcuts that are new or ask for more, each by its name. */
function AddedDesktop({ desktop }: { desktop: NonNullable<AddedPermissionSet['desktop']> }) {
  const windows = new Map<string, string[]>()
  for (const window of items(desktop.windows)) {
    const about = windowLine(window)
    windows.set(about, [...(windows.get(about) ?? []), String(window.id)])
  }
  const opens = items(desktop.windows).filter(window => window.openOnEnable === true).map(window => String(window.id))
  const shortcuts = items(desktop.shortcuts)
  return (
    <div data-permission="desktop">
      <Box Icon={Monitor} heading={i18nT('components.appstore.trustAppModal.desktop_heading')}>
        {[...windows].map(([about, ids]) => <Named key={about} names={ids}>{line(about)}</Named>)}
        {opens.length > 0 && <Named names={opens}>{line(i18nT('components.appstore.updateAsk.opens_by_itself'))}</Named>}
        {shortcuts.length > 0 && line(i18nT('components.appstore.trustAppModal.desktop_shortcuts'))}
        {shortcuts.map(shortcut => (
          <div key={String(shortcut.id)} className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1">
            <span className="text-muted break-all">{String(shortcut.id)}</span>
            {shortcutKeys(shortcut).map(keys => <code key={keys} className={CODE}>{keys}</code>)}
          </div>
        ))}
      </Box>
    </div>
  )
}

/**
 * The chats an app may newly open. A changed declaration names only what changed, and the
 * agents each memory mode is new for. The key its chats are stored under says nothing to a
 * person, so a new declaration leaves it to the terminal's list; one that changed is named
 * here as the manifest has it.
 */
function AddedLaunch({ launch }: { launch: Item }) {
  const agents = strings(launch.agents)
  const names = agents.join(', ')
  const folder = typeof launch.folder === 'string' ? launch.folder : ''
  const whole = launch.changed !== true
  const modes = strings(launch.memoryModes)
  // As `name: value` of the manifest, for what the sentence below does not say.
  const { keyPrefix, ownKey } = whole ? {} as Item : launch
  // Of a change: which agents get which memory modes with it.
  const gains = items(launch.gains).map(gain => [['memoryModes', `(${strings(gain.agents).join(', ')})`].join(' '), gain.memoryModes])
  const rest = Object.entries({
    keyPrefix, ownKey,
    folder: agents.length > 0 && folder ? undefined : launch.folder,
    memoryModes: whole && modes.join() === 'persistent' ? undefined : launch.memoryModes,
    ...Object.fromEntries(gains),
  }).filter(([, value]) => value !== undefined).map(([name, value]) => `${name}: ${Array.isArray(value) ? value.join(', ') : value === '' ? '""' : String(value)}`)
  return (
    <Box Icon={MessagesSquare} heading={i18nT('components.appstore.trustAppModal.chat_launch_heading')}>
      {agents.length > 0 && line(folder
        ? i18nT('components.appstore.trustAppModal.chat_launch_desc', { agents: names, folder })
        : i18nT('components.appstore.trustAppModal.chat_launch_desc_unfiled', { agents: names }))}
      {rest.length > 0 && <Named names={rest} />}
    </Box>
  )
}

function permissionLine(app: string, family: string, value: unknown): ReactNode {
  switch (family) {
    case 'chatLaunch':
      if (!value || typeof value !== 'object') break
      return <AddedLaunch launch={value as Item} />
    case 'chatSlots':
      return <Box Icon={MessagesSquare} heading={i18nT('components.appstore.trustAppModal.chat_slots_heading')}>{line(i18nT('components.appstore.trustAppModal.chat_slots_desc'))}</Box>
    case 'hiddenSessions':
      return <Box Icon={EyeOff} heading={i18nT('components.appstore.trustAppModal.hidden_sessions_heading')}>{line(i18nT('components.appstore.trustAppModal.hidden_sessions_desc'))}</Box>
    case 'sandboxedChildren':
      return <Box Icon={Cpu} heading={i18nT('components.appstore.trustAppModal.sandboxed_children_heading')}>{line(i18nT('components.appstore.trustAppModal.sandboxed_children_desc'))}</Box>
    case 'webhookSource':
      return <Box Icon={Webhook} heading={i18nT('components.appstore.trustAppModal.webhook_source_heading')}>{line(i18nT('components.appstore.trustAppModal.webhook_source_desc', { source: app }))}</Box>
    case 'mcpInventory':
      return <Box Icon={Plug} heading={i18nT('components.appstore.trustAppModal.mcp_inventory_heading')}>{line(i18nT('components.appstore.trustAppModal.mcp_inventory_desc'))}</Box>
    case 'mcpTools':
      if (strings(value).length === 0) return line(i18nT('components.appstore.updateAsk.mcp_tools_all'))
      return (
        <Box Icon={Plug} heading={i18nT('pages.appDetailPage.mcp_tools')}>
          <div className="flex flex-wrap gap-1">{strings(value).map(tool => <code key={tool} className={CODE}>{tool}</code>)}</div>
        </Box>
      )
    case 'spawn': return line(i18nT('components.appstore.updateAsk.spawn'))
    case 'jobs': return line(i18nT('components.appstore.updateAsk.jobs'))
    case 'agentTurns': return line(i18nT('components.appstore.updateAsk.agent_turns'))
    case 'proposeCrewmate': return line(i18nT('components.appstore.updateAsk.propose_crewmate'))
    case 'exposeToApps': return line(i18nT('components.appstore.updateAsk.expose_to_apps', { apps: fmtList(strings(value)) }))
    case 'storage': return line(i18nT('pages.appDetailPage.storage_yes'))
    case 'cron': return line(i18nT('pages.appDetailPage.cron_yes'))
    case 'network': return line(i18nT('pages.appDetailPage.network_yes'))
    case 'memory': return line(memoryAccessLabel(String(value)))
  }
  return <code className={CODE}>{family}</code>
}

export default function AddedPermissions({ app, added }: { app: string; added: AddedPermissionSet }) {
  return (
    <div className="flex flex-col gap-2.5 text-[13px]" data-testid="added-permissions">
      {line(i18nT('components.appstore.updateAsk.lead'))}
      {Object.entries(added.permissions ?? {}).map(([family, value]) => (
        <div key={family} data-permission={family}>{permissionLine(app, family, value)}</div>
      ))}
      {added.desktop && <AddedDesktop desktop={added.desktop} />}
    </div>
  )
}
