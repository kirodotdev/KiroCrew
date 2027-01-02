/**
 * Change-card kind registry: for every kind the gateway can propose, the fixed
 * component and wording the dashboard renders. The agent picks a kind and fills its
 * params; it never supplies a component, a form or a request address.
 */
import { createElement, type ComponentType, type ReactNode } from 'react'
import { AlarmClock, Anchor, AppWindow, BookPlus, BookX, Brain,
  CalendarClock, Cog, FolderCog, Workflow, Goal, Gauge, KeyRound, LayoutDashboard, Link2, Palette, Plug, Power, RotateCw, ShieldCheck, ShieldOff, UserPlus, UserCog, Wrench, LayoutTemplate, PackagePlus, PackageOpen, Puzzle,
  type LucideIcon,
} from 'lucide-react'
import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import { RESTART_CARD_KIND, type Card, type CardChange, type CardKind } from '../api/cards'
import { GOAL_HEARTBEAT_FIELD, GoalHeartbeatOption, HOOK_SCOPE_OFFER_FIELD, HookRiskNote, HookScopeOptions, MCP_SHARE_OFFER_FIELD, McpServerOptions, NoBody, OneCrewmateBody, OwnerActionNoticeBody, ScheduleBody, type KindBodyProps } from './kindBodies'
import { ConnectionConnectBody } from './ConnectionAppSetup'
import { ImportFilesBody } from './ImportFilesBody'
import { APP_BODY_FIELDS, AppToolsBody } from './AppToolsBody'
import { SKILL_BODY_FIELDS, SkillFilesBody } from './SkillFilesBody'
import { MEMORY_ROW_FIELD, MemoryChangesBody, memoryCounts, memorySendCount } from './MemoryChangesBody'
import { cardTimezone, fmtOneShot, isOneShot } from './oneShot'
import { RestartCardBody, restartApplies } from './RestartCardBody'
import { askingChats, declinesOwnLines, RestartCardRows, type KindRowsProps } from './RestartCardRows'

export interface CardKindSpec {
  icon: LucideIcon
  /** The kind's short name, shown above the title. */
  label: () => string
  /** The primary button: the concrete action, never a bare "OK". */
  primary: (card?: Card) => string
  /** The decline button, when a bare "Decline" does not say what declining means here;
   *  *slot* is the chat the card is drawn in. */
  decline?: (card?: Card, slot?: string) => string
  /** One line beside the primary button: what the press does and how to take it back. */
  pressNote?: (card?: Card) => string
  /** The kind's own `code_exec` warning, when the generic one misstates when or where code runs. */
  riskNote?: (card?: Card) => ReactNode
  /** The consent box's own words, when they can say what the press lets run; the box
   *  then stands alone in the warning, which would only repeat it, unless the kind has
   *  a `widenNote`. `null`: the shared warning and box. */
  widenAck?: (card: Card) => string | null
  /** The kind's own widen warning, read above the box: what the box does not say. */
  widenNote?: (card: Card) => string
  /** A page the finished card links to, where the change it made is managed. */
  resultLink?: { to: string | ((card: Card) => string); label: () => string }
  Body: ComponentType<KindBodyProps>
  /** The kind's own drawing of its change rows, in place of the shared list. */
  Rows?: ComponentType<KindRowsProps>
  /** An option of the primary press, or a line to read before it, drawn after the
   *  reason, just above the buttons. */
  Option?: ComponentType<KindBodyProps>
  /** The reason row's label, when the proposer's name is not the right one. */
  reasonLabel?: () => string
  /** The change rows read first, above the warning, in this order: what the change does. */
  leadFields?: readonly string[]
  /** Whether the card has a press at all; a restart card a gateway cannot run has none. */
  applies?: (card: Card) => boolean
}

/** The value a card's row of *field* names, or "". */
function rowAfter(card: Pick<Card, 'changes'>, field: string): string {
  const v = card.changes.find(c => c.field === field)?.after
  return typeof v === 'string' ? v : ''
}

/** An app or plugin card that trusts the app asks, in its consent box, to let that app
 *  run code here. */
function trustAck(card: Card): string | null {
  const name = card.changes.some(c => c.field === 'app_trust') ? selfChangeName(card) : ''
  return name ? i18nT('components.changeCards.risk_widen_ack_run_code', { name }) : null
}

/** The consent box of a card that trusts an app already there: what its code reaches,
 *  in the trust prompt's words. */
function trustReachAck(card: Card): string {
  return i18nT('components.changeCards.risk_trust_app_ack', { name: selfChangeName(card) })
}

/** An installed app's own App Store page, or the App Store when the name is unknown. */
function appPage(name: string): string {
  return name ? `/apps/detail/${encodeURIComponent(name)}` : '/apps'
}

// Where each kind's change is managed afterwards, which a card that cannot be
// undone any more points to.
const SCHEDULE_LINK = { to: '/schedule', label: () => i18nT('pages.schedulePage.schedule') }
const WORKFLOWS_LINK = { to: '/capabilities?tab=workflows', label: () => i18nT('pages.capabilitiesPage.workflows_label') }
const SKILLS_LINK = { to: '/capabilities?tab=skills', label: () => i18nT('pages.capabilitiesPage.skills_label') }
const TRUSTED_APPS_LINK = { to: '/settings/security/apps', label: () => i18nT('pages.settings.securityPanel.third_party_apps_section') }
const APPS_LINK = { to: '/apps', label: () => i18nT('components.appHost.apps') }
const APP_LINK = { to: (card: Card) => appPage(String(card.params.name ?? '')), label: () => i18nT('components.appHost.apps') }

/** Where a finished card links to, or null when its kind has no page. */
export function resultLinkTo(spec: CardKindSpec | null, card: Card): string | null {
  const link = spec?.resultLink
  if (!link) return null
  return typeof link.to === 'function' ? link.to(card) : link.to
}

/** The switches a check-ins card can turn on or off; its other fields are timing. */
const CHECK_IN_SWITCHES: ReadonlySet<string> = new Set(['daily', 'weekly', 'monthly', 'heartbeat'])
/** Owner actions whose yes keeps working after the press: a host stays attached and every
 * new pod signs in the way the owner set (and keeps the saved key on its machine). */
function isLastingOwnerAction(kind: string): boolean {
  return kind === 'host.attach' || kind === 'pod_sign_in.set_mode' || kind === 'pod_sign_in.set_key'
}

/** An attach card's warning names the machine the pod runs on (`user@host`), which is
 * not the one the owner is reading the card on. */
function attachRiskNote(card?: Card): string {
  const name = (card?.params.facts as { name?: unknown } | undefined)?.name
  return card?.params.kind === 'host.attach' && typeof name === 'string' && name
    ? i18nT('components.changeCards.risk_code_exec_on', { machine: name })
    : i18nT('components.changeCards.risk_code_exec')
}

/**
 * A check-ins card's primary names what the press does, read from the rows the
 * gateway built (a switch restated at its current value gets no row and is not
 * written): only switches turned on says "Turn on", only switches turned off
 * says "Turn off", and a mix or a timing-only change says "Save".
 */
function checkInsPrimary(card?: Card): string {
  const set = (card?.changes ?? [])
    .map(c => (c.field && CHECK_IN_SWITCHES.has(c.field) ? card?.params[c.field] : undefined))
    .filter((v): v is boolean => typeof v === 'boolean')
  if (set.length > 0 && set.every(v => v)) return i18nT('components.changeCards.primary_crewmate_check_ins')
  if (set.length > 0 && set.every(v => !v)) return i18nT('components.changeCards.primary_crewmate_check_ins_off')
  return i18nT('components.changeCards.primary_crewmate_check_ins_save')
}

/** A memory card's press note: only the sentences for what the ticked rows do. */
function memoryPressNote(card?: Card): string {
  const { deleted, edited } = card ? memoryCounts(card) : { deleted: 0, edited: 0 }
  return [
    deleted ? i18nT('components.changeCards.note_crewmate_memory_delete') : '',
    edited ? i18nT('components.changeCards.note_crewmate_memory_edit') : '',
  ].filter(Boolean).join(' ')
}

/** A restart card's Apply: one press applies what every asking chat asked for, and says so. */
function restartPrimary(card?: Card): string {
  const chats = card ? askingChats(card).length : 0
  if (chats > 2) return i18nT('components.changeCards.primary_restart_all')
  if (chats === 2) return i18nT('components.changeCards.primary_restart_both')
  return i18nT('components.changeCards.primary_restart_gateway')
}

export const CARD_REGISTRY: Record<CardKind, CardKindSpec> = {
  'setting.change': {
    icon: Cog, label: () => i18nT('components.changeCards.kind_setting_change'),
    primary: () => i18nT('components.changeCards.primary_setting_change'), Body: NoBody,
  },
  'restart.gateway': {
    icon: RotateCw, label: () => i18nT('components.changeCards.kind_restart_gateway'),
    primary: restartPrimary, Body: NoBody,
    // What the press would cut is read just above the buttons.
    Option: RestartCardBody,
    Rows: RestartCardRows,
    decline: (card, slot) => card && declinesOwnLines(card, slot)
      ? i18nT('components.changeCards.decline_restart_own')
      : i18nT('components.changeCards.cancel'),
    applies: restartApplies,
  },
  'schedule.create': {
    icon: CalendarClock, label: () => i18nT('components.changeCards.kind_schedule_create'),
    resultLink: SCHEDULE_LINK,
    // A one-shot is what a person calls a reminder, and it is the word Mate
    // uses when it points at this button: the label has to match what it says.
    primary: card => i18nT(card && isOneShot(card)
      ? 'components.changeCards.primary_schedule_once'
      : 'components.changeCards.primary_schedule_create'), Body: ScheduleBody,
  },
  'schedule.update': {
    icon: CalendarClock, label: () => i18nT('components.changeCards.kind_schedule_update'),
    resultLink: SCHEDULE_LINK,
    primary: () => i18nT('components.changeCards.primary_schedule_update'), Body: ScheduleBody,
  },
  'crewmate.create': {
    icon: UserPlus, label: () => i18nT('components.changeCards.kind_crewmate_create'),
    primary: () => i18nT('components.changeCards.primary_crewmate_create'), Body: ScheduleBody,
  },
  'crewmate.import': {
    icon: UserPlus, label: () => i18nT('components.changeCards.kind_crewmate_import'),
    primary: () => i18nT('components.changeCards.primary_crewmate_import'), Body: ImportFilesBody,
    decline: () => i18nT('components.changeCards.decline_crewmate_import'),
    pressNote: () => i18nT('components.changeCards.note_crewmate_import'),
  },
  'crewmate.update': {
    icon: UserCog, label: () => i18nT('components.changeCards.kind_crewmate_update'),
    primary: () => i18nT('components.changeCards.primary_crewmate_update'), Body: OneCrewmateBody,
  },
  'crewmate.capabilities': {
    icon: Wrench, label: () => i18nT('components.changeCards.kind_crewmate_capabilities'),
    primary: () => i18nT('components.changeCards.primary_crewmate_capabilities'), Body: OneCrewmateBody,
  },
  'crewmate.goal': {
    icon: Goal, label: () => i18nT('components.changeCards.kind_crewmate_goal'),
    primary: () => i18nT('components.changeCards.primary_crewmate_goal'), Body: OneCrewmateBody,
    Option: GoalHeartbeatOption,
  },
  'crewmate.key_results': {
    icon: Gauge, label: () => i18nT('components.changeCards.kind_crewmate_key_results'),
    primary: () => i18nT('components.changeCards.primary_crewmate_key_results'), Body: OneCrewmateBody,
  },
  'crewmate.check_ins': {
    icon: AlarmClock, label: () => i18nT('components.changeCards.kind_crewmate_check_ins'),
    primary: checkInsPrimary, Body: OneCrewmateBody,
  },
  'crewmate.dashboard_page': {
    icon: LayoutDashboard, label: () => i18nT('components.changeCards.kind_crewmate_dashboard_page'),
    primary: () => i18nT('components.changeCards.primary_crewmate_dashboard_page'), Body: OneCrewmateBody,
  },
  'crewmate.memory': {
    icon: Brain, label: () => i18nT('components.changeCards.kind_crewmate_memory'),
    primary: () => i18nT('components.changeCards.primary_crewmate_memory'),
    pressNote: card => memoryPressNote(card),
    Body: MemoryChangesBody,
  },
  'memory.send': {
    icon: Brain, label: () => i18nT('components.changeCards.kind_crewmate_memory'),
    primary: () => i18nT('components.changeCards.primary_memory_send'),
    pressNote: () => i18nT('components.changeCards.note_memory_send'),
    Body: MemoryChangesBody,
  },
  'template.update': {
    icon: LayoutTemplate, label: () => i18nT('components.changeCards.kind_template_update'),
    primary: () => i18nT('components.changeCards.primary_template_update'), Body: NoBody,
  },
  'template.mcp_server': {
    icon: PackagePlus, label: () => i18nT('components.changeCards.kind_template_mcp_server'),
    primary: () => i18nT('components.changeCards.primary_template_mcp_server'), Body: NoBody,
  },
  'mcp.install': {
    icon: PackagePlus, label: () => i18nT('components.changeCards.kind_mcp_install'),
    primary: () => i18nT('components.changeCards.primary_mcp_install'), Body: NoBody,
  },
  'mcp.add_custom': {
    icon: PackageOpen, label: () => i18nT('components.changeCards.kind_mcp_add_custom'),
    primary: () => i18nT('components.changeCards.primary_mcp_add_custom'), Body: NoBody,
  },
  'mcp.toggle': {
    icon: Power, label: () => i18nT('components.changeCards.kind_mcp_toggle'),
    primary: () => i18nT('components.changeCards.primary_mcp_toggle'), Body: NoBody,
  },
  'mcp.server': {
    icon: PackageOpen, label: () => i18nT('components.changeCards.kind_template_mcp_server'),
    // A project add says what the press gets; the Folder and File rows say where.
    primary: card => card?.params.target === 'project'
      ? i18nT('components.changeCards.primary_mcp_server_project', { name: String(card.params.server ?? '') })
      : i18nT('components.changeCards.primary_mcp_server'),
    decline: () => i18nT('components.changeCards.decline_mcp_server'),
    reasonLabel: () => i18nT('components.changeCards.reason_why'),
    Body: NoBody, Option: McpServerOptions,
  },
  'mcp.project_server': {
    icon: PackageOpen, label: () => i18nT('components.changeCards.kind_template_mcp_server'),
    primary: card => card?.params.server
      ? i18nT('components.changeCards.primary_mcp_project_server_named', { server: String(card.params.server) })
      : i18nT('components.changeCards.primary_mcp_project_server'),
    decline: () => i18nT('components.changeCards.decline_mcp_project_server'),
    reasonLabel: () => i18nT('components.changeCards.reason_why'),
    Body: NoBody,
  },
  'owner.action': {
    // The title is the gateway's line for the action; the press is the owner's yes. A yes
    // whose effect lasts (an attached host, the pods' sign-in) is not "once".
    icon: ShieldCheck, label: () => i18nT('components.changeCards.kind_owner_action'),
    primary: card => i18nT(isLastingOwnerAction(String(card?.params.kind ?? ''))
      ? 'components.changeCards.primary_owner_action_lasting'
      : 'components.changeCards.primary_owner_action'),
    decline: () => i18nT('components.changeCards.decline_owner_action'),
    riskNote: attachRiskNote,
    // The attach sentence in the owner's language, by its id (`facts.notice_id`).
    Body: OwnerActionNoticeBody,
  },
  'owner.grant': {
    // The heading asks (the card is a question, not a grant already made), and the no is
    // the owner action card's own word.
    icon: ShieldCheck, label: () => i18nT('components.changeCards.kind_owner_action_grant'),
    primary: () => i18nT('components.changeCards.primary_owner_action_grant'),
    decline: () => i18nT('components.changeCards.decline_owner_action'),
    Body: NoBody,
  },
  'owner.revoke': {
    // Its own header and decline: "Decline" on a card that stops a grant reads as a
    // double negative, so the no says what it keeps.
    icon: ShieldOff, label: () => i18nT('components.changeCards.kind_owner_action_revoke'),
    primary: () => i18nT('components.changeCards.primary_owner_action_revoke'),
    decline: () => i18nT('components.changeCards.decline_owner_action_revoke'),
    Body: NoBody,
  },
  'connection.connect': {
    icon: Link2, label: () => i18nT('components.changeCards.kind_connection_connect'),
    primary: () => i18nT('components.changeCards.primary_connection_connect'), Body: ConnectionConnectBody,
  },
  'secret.save': {
    icon: KeyRound, label: () => i18nT('components.changeCards.kind_secret_save'),
    primary: () => i18nT('components.changeCards.primary_secret_save'), Body: NoBody,
  },
  'trust.app': {
    icon: ShieldCheck, label: () => i18nT('components.changeCards.kind_trust_app'),
    resultLink: TRUSTED_APPS_LINK,
    primary: () => i18nT('components.changeCards.primary_trust_app'), Body: NoBody,
    widenAck: trustReachAck,
    widenNote: card => i18nT('components.changeCards.risk_trust_app', { name: selfChangeName(card) }),
  },
  denied_command: {
    icon: ShieldOff, label: () => i18nT('components.changeCards.kind_denied_command'),
    resultLink: { to: '/settings/security/rules', label: () => i18nT('pages.settings.securityPanel.denied_commands') },
    primary: () => i18nT('components.changeCards.primary_denied_command'), Body: NoBody,
  },
  'folder.steering': {
    // The Folder settings section's own name, so the card reads as that setting.
    icon: FolderCog, label: () => i18nT('components.folderConfigModal.steering_dirs'),
    primary: () => i18nT('components.changeCards.primary_setting_change'), Body: NoBody,
  },
  'workflow.save': {
    icon: Workflow, label: () => i18nT('components.changeCards.kind_workflow_save'),
    resultLink: WORKFLOWS_LINK,
    primary: () => i18nT('components.changeCards.primary_workflow_save'),
    riskNote: () => i18nT('components.changeCards.risk_workflow'),
    decline: () => i18nT('components.changeCards.decline_workflow_save'),
    pressNote: () => i18nT('components.changeCards.press_workflow_save'), Body: NoBody,
  },
  'theme.install': {
    icon: Palette, label: () => i18nT('components.changeCards.kind_theme_install'),
    primary: card => i18nT(card && themeAction(card) === 'update'
      ? 'components.changeCards.primary_theme_update'
      : 'components.changeCards.primary_theme_install'),
    riskNote: () => i18nT('components.changeCards.risk_theme_install'),
    Body: NoBody,
  },
  'workflow.update': {
    icon: Workflow, label: () => i18nT('components.changeCards.kind_workflow_update'),
    resultLink: WORKFLOWS_LINK,
    primary: () => i18nT('components.changeCards.primary_workflow_update'),
    riskNote: () => i18nT('components.changeCards.risk_workflow'),
    pressNote: () => i18nT('components.changeCards.press_workflow_update'), Body: NoBody,
  },
  'hook.create': {
    icon: Anchor, label: () => i18nT('components.changeCards.kind_hook_create'),
    primary: () => i18nT('components.changeCards.primary_hook_create'),
    riskNote: () => createElement(HookRiskNote),
    resultLink: { to: '/hooks', label: () => i18nT('pages.hooksPage.hooks') },
    reasonLabel: () => i18nT('components.changeCards.reason_why'),
    // The bot's own words, what the system says happens when the hook matches, then
    // the line the agent reads when the hook stops a step.
    leadFields: ['hook_does', 'hook_effect', 'hook_block_message'],
    Body: NoBody, Option: HookScopeOptions,
  },
  'app.install': {
    icon: AppWindow, label: () => i18nT('components.changeCards.kind_app'),
    primary: () => i18nT('components.changeCards.primary_app_install'),
    widenAck: trustAck,
    resultLink: APP_LINK,
    Body: AppToolsBody,
  },
  'app.update': {
    icon: AppWindow, label: () => i18nT('components.changeCards.kind_app'),
    primary: () => i18nT('components.changeCards.primary_app_update'),
    // Widens only when it moves a local folder's trust to the repository.
    widenAck: trustReachAck,
    widenNote: card => i18nT('components.changeCards.risk_trust_app_update', { name: selfChangeName(card) }),
    resultLink: APP_LINK, Body: AppToolsBody,
  },
  'app.uninstall': {
    icon: AppWindow, label: () => i18nT('components.changeCards.kind_app'),
    primary: () => i18nT('components.changeCards.primary_app_uninstall'),
    resultLink: APPS_LINK, Body: NoBody,
  },
  'app.enable': {
    icon: AppWindow, label: () => i18nT('components.changeCards.kind_app'),
    primary: () => i18nT('components.changeCards.primary_app_enable'),
    resultLink: APP_LINK, Body: AppToolsBody,
  },
  'app.disable': {
    icon: AppWindow, label: () => i18nT('components.changeCards.kind_app'),
    primary: () => i18nT('components.changeCards.primary_app_disable'),
    resultLink: APP_LINK, Body: NoBody,
  },
  'skill.install': {
    icon: BookPlus, label: () => i18nT('components.changeCards.kind_skill'),
    primary: () => i18nT('components.changeCards.primary_skill_install'),
    resultLink: SKILLS_LINK, Body: SkillFilesBody,
  },
  'skill.remove': {
    icon: BookX, label: () => i18nT('components.changeCards.kind_skill'),
    primary: () => i18nT('components.changeCards.primary_skill_remove'),
    resultLink: SKILLS_LINK, Body: NoBody,
  },
  'plugin.import': {
    icon: Puzzle, label: () => i18nT('components.changeCards.kind_plugin'),
    primary: () => i18nT('components.changeCards.primary_plugin_import'),
    widenAck: trustAck,
    resultLink: { to: card => appPage(rowAfter(card, 'app_name')), label: () => i18nT('components.appHost.apps') },
    Body: NoBody,
  },
}

/** A kind the dashboard does not know renders nothing actionable. */
export function specFor(kind: string): CardKindSpec | null {
  return Object.prototype.hasOwnProperty.call(CARD_REGISTRY, kind) ? CARD_REGISTRY[kind as CardKind] : null
}

/** The undo button, named for what it actually does (the gateway's `undo_label`). */
export function undoLabelFor(card: Pick<Card, 'undo_label'>): string {
  // An Undo that does what another card's press does is named as that press is.
  switch (card.undo_label) {
    case 'delete_secret': return i18nT('components.changeCards.undo_delete_secret')
    case 'uninstall_app': return i18nT('components.changeCards.primary_app_uninstall')
    case 'reinstall_app': return i18nT('components.changeCards.undo_reinstall_app')
    case 'turn_off_app': return i18nT('components.changeCards.primary_app_disable')
    case 'turn_on_app': return i18nT('components.changeCards.primary_app_enable')
    case 'remove_skill': return i18nT('components.changeCards.primary_skill_remove')
  }
  return i18nT('components.changeCards.undo')
}

/** The icon of a kind this build does not know. */
export const FALLBACK_ICON: LucideIcon = Plug

/** How a one-item edit of a list setting reads: the list it really edits and
 *  what the person will see. The Settings control's own label can say the
 *  opposite ("Selectable Models" edits the HIDDEN list), so an entry here wins
 *  over it; mirrors the gateway's `LIST_SETTING_WORDING`. */
interface ListWording {
  label: () => string
  add: (item: string) => string
  remove: (item: string) => string
}

const HIDDEN_MODELS: ListWording = {
  label: () => i18nT('components.changeCards.hidden_models_label'),
  add: item => i18nT('components.changeCards.hidden_models_hide', { item }),
  remove: item => i18nT('components.changeCards.hidden_models_show', { item }),
}

/** By registry id, and by the `path` form a card may carry instead. */
const LIST_WORDING: Record<string, ListWording> = {
  'chat.selectable-models': HIDDEN_MODELS,
  'dashboard.model_picker_hidden_models': HIDDEN_MODELS,
}

interface ListOp { op: 'add' | 'remove'; item: string; wording: ListWording | null }

/** The add/remove of a list setting card, or null for any other card. */
function listOp(card: Pick<Card, 'kind' | 'params'>): ListOp | null {
  if (card.kind !== 'setting.change') return null
  const { op, item, setting_id: settingId, path } = card.params
  if ((op !== 'add' && op !== 'remove') || typeof item !== 'string') return null
  const id = typeof settingId === 'string' ? settingId : typeof path === 'string' ? path : ''
  const wording = Object.prototype.hasOwnProperty.call(LIST_WORDING, id) ? LIST_WORDING[id] : null
  return { op, item, wording }
}

/** The card's title in the reader's language where the dashboard owns the
 *  wording (a list setting's add/remove, the import); otherwise
 *  the gateway's title. */
/** An `mcp.server` card's title in the reader's language: "Add server: weather". */
function mcpServerTitle(params: Card['params']): string | null {
  const name = params?.server
  if (typeof name !== 'string' || !name) return null
  if (params.action === 'add') return i18nT('components.changeCards.title_mcp_server_add', { name })
  if (params.action === 'change') return i18nT('components.changeCards.title_mcp_server_change', { name })
  if (params.action === 'remove') return i18nT('components.changeCards.title_mcp_server_remove', { name })
  return null
}

/** A `theme.install` card's action from its `action` row, or null for an older card. */
function themeAction(card: Pick<Card, 'changes'>): 'install' | 'update' | null {
  const action = card.changes.find(c => c.field === 'action')?.action
  return action === 'install' || action === 'update' ? action : null
}

/** One `theme.install` row in the reader's language: its label and fixed words,
 *  never the pack's name (in the `theme` row) or the folder path. */
function themeRow(c: CardChange): CardChange {
  switch (c.field) {
    case 'theme': return { ...c, label: i18nT('components.changeCards.theme_row_theme') }
    case 'source': return {
      ...c,
      label: i18nT('components.changeCards.theme_row_source'),
      ...(typeof c.path === 'string'
        ? { after: i18nT('components.changeCards.theme_source_local', { path: c.path }) }
        : {}),
    }
    case 'level': return { ...c, label: i18nT('components.changeCards.theme_row_level') }
    default: return c
  }
}

/** A `theme.install` card's title in the reader's language, or null without its structured rows. */
function themeTitle(card: Pick<Card, 'changes'>): string | null {
  const action = themeAction(card)
  const name = card.changes.find(c => c.field === 'theme')?.name
  if (!action || typeof name !== 'string' || !name) return null
  return i18nT(action === 'update'
    ? 'components.changeCards.title_theme_update'
    : 'components.changeCards.title_theme_install', { name })
}

/** The `field` of a restart card's last row, the restart itself (`change_card_restart`). */
export const RESTART_ROW_FIELD = 'restart'

/** A restart card's title in the reader's language: its one setting, or how many it applies. */
function restartTitle(card: Pick<Card, 'params' | 'title' | 'changes'>): string {
  const joined: unknown[] = Array.isArray(card.params?.changes) ? card.params.changes : []
  const n = joined.length
  const label = card.changes.find(c => c.field !== RESTART_ROW_FIELD)?.label
  // One list edit (`op`) is titled by the gateway's own add or remove wording.
  const listEdit = n === 1 && !!joined[0] && typeof joined[0] === 'object' && 'op' in joined[0]
  if (n === 1 && label && !listEdit) return i18nT('components.changeCards.title_restart_setting', { label })
  if (n > 1) return i18nT('components.changeCards.title_restart_settings', { count: n, formatted: fmtNumber(n) })
  return card.title
}

/** A restart card's Restart row in the reader's language; why it cannot run stays the gateway's. */
function restartRow(row: CardChange): CardChange {
  const after = typeof row.refusal === 'string'
    ? i18nT('components.changeCards.restart_row_cannot', { reason: row.refusal })
    : i18nT('components.changeCards.restart_row_after')
  return { ...row, label: i18nT('components.changeCards.restart_row_label'), after }
}

export function cardTitle(card: Pick<Card, 'kind' | 'params' | 'title' | 'changes'> & Partial<Pick<Card, 'scope'>>): string {
  // The gateway's title is English; the import's is rebuilt in the reader's language.
  if (card.kind === RESTART_CARD_KIND) return restartTitle(card)
  const name = card.kind === 'crewmate.import' ? card.params?.name : undefined
  if (typeof name === 'string' && name) return i18nT('components.changeCards.title_crewmate_import', { name })
  if (card.kind === 'crewmate.memory') {
    const who = card.scope?.members?.[0] || String(card.params.member ?? '')
    const { deleted, edited } = memoryCounts(card)
    if (deleted && edited) return i18nT('components.changeCards.title_crewmate_memory_both', { name: who, deleted, edited })
    if (deleted) return i18nT('components.changeCards.title_crewmate_memory_delete', { name: who, n: deleted })
    return i18nT('components.changeCards.title_crewmate_memory_edit', { name: who, n: edited })
  }
  if (card.kind === 'hook.create' && typeof card.params?.name === 'string') {
    return i18nT('components.changeCards.title_hook_create', { name: card.params.name })
  }
  if (card.kind === 'memory.send') {
    const name = card.scope?.members?.[0] || String(card.params.to ?? '')
    const count = memorySendCount(card)
    return i18nT('components.changeCards.title_memory_send', { name, count, formatted: fmtNumber(count) })
  }
  const server = card.kind === 'mcp.server' ? mcpServerTitle(card.params) : null
  if (server) return server
  const theme = card.kind === 'theme.install' ? themeTitle(card) : null
  if (theme) return theme
  const own = selfChangeTitle(card)
  if (own) return own
  const list = listOp(card)
  if (!list) return card.title
  if (list.wording) return list.wording[list.op](list.item)
  const label = card.changes[0]?.label
  if (!label) return card.title
  const key = list.op === 'add' ? 'components.changeCards.list_title_add' : 'components.changeCards.list_title_remove'
  return i18nT(key, { item: list.item, label })
}

/** The thing an app, skill or plugin card acts on, by kind: the name the title gives it. */
export function selfChangeName(card: Pick<Card, 'kind' | 'params' | 'changes'>): string {
  if (card.kind === 'skill.install') return rowAfter(card, 'skill_name')
  if (card.kind === 'plugin.import') return rowAfter(card, 'app_name')
  const name = card.params?.name
  return typeof name === 'string' ? name : ''
}

function selfChangeTitle(card: Pick<Card, 'kind' | 'params' | 'changes'>): string | null {
  const name = selfChangeName(card)
  if (!name) return null
  switch (card.kind) {
    case 'app.install': return i18nT('components.changeCards.title_app_install', { name })
    case 'app.update': return i18nT('components.changeCards.title_app_update', { name })
    case 'app.uninstall': return i18nT('components.changeCards.title_app_uninstall', { name })
    case 'app.enable': return i18nT('components.changeCards.title_app_enable', { name })
    case 'app.disable': return i18nT('components.changeCards.title_app_disable', { name })
    case 'skill.install': return i18nT('components.changeCards.title_skill_install', { name })
    case 'skill.remove': return i18nT('components.changeCards.title_skill_remove', { name })
    case 'plugin.import': return i18nT('components.changeCards.title_plugin_import', { name })
    default: return null
  }
}

/** True when the Affects row would only repeat the title: the gateway marks the
 *  one member as the card's own subject (`only_this_member`) and the title names
 *  that member as a whole word. A scope the gateway does not mark (a template's
 *  users, whose name can equal the template's) keeps its row. */
export function scopeRepeatsTitle(title: string, scope: Card['scope']): boolean {
  if (!scope || scope.only_this_member !== true || scope.count !== 1 || scope.members.length !== 1) return false
  const name = scope.members[0].trim()
  if (!name) return false
  const word = /[\p{L}\p{N}_]/u
  for (let at = title.indexOf(name); at !== -1; at = title.indexOf(name, at + 1)) {
    const before = title[at - 1] ?? ''
    const after = title[at + name.length] ?? ''
    if (!word.test(before) && !word.test(after)) return true
  }
  return false
}

/** A one-shot schedule's rows: no recurrence row, and its `at` row reads
 *  "Runs once" with the localized date and time. */
function oneShotChanges(card: Pick<Card, 'kind' | 'params' | 'changes' | 'once' | 'timezone'>): CardChange[] {
  const tz = cardTimezone(card)
  const when = (v: unknown) => (typeof v === 'string' || typeof v === 'number' ? fmtOneShot(v, tz) ?? v : v)
  return card.changes
    .filter(c => c.field !== 'cron_expr')
    .map(c => c.field !== 'at' ? c : {
      // The row is named here, not by the `at` edit field's label.
      ...c,
      field: undefined,
      label: i18nT('components.changeCards.schedule_once'),
      ...(c.before !== undefined ? { before: when(c.before) } : {}),
      ...(c.after !== undefined ? { after: when(c.after) } : {}),
    })
}

/** The card's change rows, a list setting's row named for the list it edits. */
export function cardChanges(card: Pick<Card, 'kind' | 'params' | 'changes'> & Partial<Pick<Card, 'once' | 'timezone'>>): CardChange[] {
  if (isOneShot(card)) return oneShotChanges(card)
  // A goal card's Heartbeat row is drawn as its checkbox (GoalBody), not a change line.
  if (card.kind === 'crewmate.goal') return card.changes.filter(c => c.field !== GOAL_HEARTBEAT_FIELD)
  // An MCP server card's sharing offer is drawn as its option (McpServerOptions).
  if (card.kind === 'mcp.server') return card.changes.filter(c => c.field !== MCP_SHARE_OFFER_FIELD)
  // A hook card's scope offer is drawn as its tick boxes (HookScopeOptions).
  if (card.kind === 'hook.create') return card.changes.filter(c => c.field !== HOOK_SCOPE_OFFER_FIELD)
  // A memory card's rows are drawn as its ticked list (MemoryChangesBody).
  if (card.kind === 'crewmate.memory' || card.kind === 'memory.send') return card.changes.filter(c => c.field !== MEMORY_ROW_FIELD)
  // A theme card's rows, which are what the owner approves, in the reader's language.
  // Its title and button already say install or update, so the action row is not drawn.
  if (card.kind === 'theme.install' && themeAction(card)) {
    return card.changes.filter(c => c.field !== 'action').map(themeRow)
  }
  // A restart card's own last row is worded here; its setting rows are the gateway's.
  if (card.kind === RESTART_CARD_KIND) return card.changes.map(c => c.field === RESTART_ROW_FIELD ? restartRow(c) : c)
  // An app card's tool and grant rows are drawn as its lists (AppToolsBody).
  if (card.kind.startsWith('app.')) return card.changes.filter(c => !c.field || !APP_BODY_FIELDS.has(c.field))
  // A skill card's files are drawn as their own list (SkillFilesBody), and its name row titles it.
  if (card.kind === 'skill.install') return card.changes.filter(c => !c.field || (!SKILL_BODY_FIELDS.has(c.field) && c.field !== 'skill_name'))
  const wording = listOp(card)?.wording
  if (!wording || card.changes.length !== 1) return card.changes
  return [{ ...card.changes[0], label: wording.label() }]
}
